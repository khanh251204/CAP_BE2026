#!/usr/bin/env python3
"""
Generator dataset kiểm thử 7 ngày (~200 giao dịch/ngày = 1.400 giao dịch)
cho dự án VoiceCashBook V1.2 — Persona: Cô Ba Thịt Tươi (Bà bán thịt).

Bao phủ:
- 7 Intent cốt lõi: ban_hang, mua_hang, chi_phi, khach_ghi_no, thu_no_khach,
  ghi_no_nha_cung_cap, tra_no_nha_cung_cap
- 3 loại sản phẩm: RESALE, RAW_MATERIAL, FINISHED_GOOD (+ BOM & quy đổi đơn vị)
- Biến động tăng giá: Ngày 4 (giá heo hơi tăng đợt 1) & Ngày 5 (tăng đợt 2 + thành phẩm)
- Đối tác: 3 Nhà cung cấp, 8 Khách hàng (sỉ & lẻ), công nợ FIFO (PAID / PARTIAL / PENDING)
- Chốt sổ từng ngày (DAY) + Ngày 6 phát sinh muộn sau giờ chốt (late_transaction -> reopen -> reclose)
- Kiểm kho hao hụt (DAMAGE) cuối tuần & các edge cases nghiệp vụ

Chạy:
    python scripts/generate_butcher_7day_dataset.py
    python scripts/generate_butcher_7day_dataset.py --tx-per-day 200 --seed 42
"""

from __future__ import annotations

import argparse
import csv
import json
import random
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from typing import Any


D = Decimal


def money(val: Decimal | float | int) -> int:
    return int(D(str(val)).quantize(D("1"), rounding=ROUND_HALF_UP))


def qty_round(val: Decimal | float) -> float:
    return float(D(str(val)).quantize(D("0.01"), rounding=ROUND_HALF_UP))


@dataclass
class DebtEntry:
    debt_ref: str
    day: int
    timestamp: str
    counterparty: str
    direction: str  # RECEIVABLE | PAYABLE
    original_amount: int
    remaining_debt: int
    source_tx_id: str


@dataclass
class LedgerState:
    stock: dict[str, Decimal] = field(default_factory=dict)
    buy_price: dict[str, int] = field(default_factory=dict)
    sell_price: dict[str, int] = field(default_factory=dict)
    debts: list[DebtEntry] = field(default_factory=list)
    debt_counter: int = 0

    def add_debt(
        self,
        day: int,
        ts: str,
        counterparty: str,
        direction: str,
        amount: int,
        tx_id: str,
    ) -> DebtEntry:
        self.debt_counter += 1
        entry = DebtEntry(
            debt_ref=f"DEBT-{self.debt_counter:04d}",
            day=day,
            timestamp=ts,
            counterparty=counterparty,
            direction=direction,
            original_amount=amount,
            remaining_debt=amount,
            source_tx_id=tx_id,
        )
        self.debts.append(entry)
        return entry

    def outstanding(self, counterparty: str, direction: str) -> int:
        return sum(
            d.remaining_debt
            for d in self.debts
            if d.counterparty == counterparty and d.direction == direction and d.remaining_debt > 0
        )

    def total_outstanding(self, direction: str) -> int:
        return sum(d.remaining_debt for d in self.debts if d.direction == direction and d.remaining_debt > 0)

    def pay_fifo(self, counterparty: str, direction: str, amount: int) -> tuple[int, list[dict[str, Any]]]:
        """Trả nợ theo FIFO (cũ nhất trước). Trả về (số tiền thực trả, chi tiết phân bổ)."""
        avail = self.outstanding(counterparty, direction)
        to_pay = min(amount, avail)
        remaining = to_pay
        allocations: list[dict[str, Any]] = []
        for d in self.debts:
            if remaining <= 0:
                break
            if d.counterparty != counterparty or d.direction != direction or d.remaining_debt <= 0:
                continue
            deduct = min(d.remaining_debt, remaining)
            d.remaining_debt -= deduct
            remaining -= deduct
            allocations.append(
                {
                    "debt_ref": d.debt_ref,
                    "deducted": deduct,
                    "remaining_after": d.remaining_debt,
                    "status_after": "PAID" if d.remaining_debt == 0 else "PARTIAL",
                }
            )
        return to_pay, allocations


# ==============================================================================
# MASTER DATA — SẠP THỊT TƯƠI CÔ BA (V1.2)
# ==============================================================================
SUPPLIERS = [
    {"name": "Lò mổ Út Tám", "phone": "0901112233", "note": "NCC thịt heo chính, hay cho gối đầu công nợ"},
    {"name": "Đại lý gia vị Cô Tư", "phone": "0902223344", "note": "NCC gia vị ướp, lá chuối, bao bì sỉ"},
    {"name": "Trại heo Hai Lúa", "phone": "0903334455", "note": "NCC thịt dự phòng khi Út Tám tăng giá/thiếu hàng"},
]

CUSTOMERS = [
    {"name": "Quán cơm Chị Hoa", "phone": "0911112233", "tier": "WHOLESALE", "note": "Khách sỉ, hay mua chịu & trả nợ FIFO"},
    {"name": "Quán bún Anh Tuấn", "phone": "0913334455", "tier": "WHOLESALE", "note": "Khách sỉ mua xương, sườn, chả lụa"},
    {"name": "Quán phở Chú Tư", "phone": "0915556677", "tier": "WHOLESALE", "note": "Khách sỉ lấy xương ống & thịt nạc mỗi sáng"},
    {"name": "Bếp ăn Công ty Minh Phát", "phone": "0916667788", "tier": "WHOLESALE", "note": "Lấy sỉ số lượng lớn, hay trả trước 50%"},
    {"name": "Bà Bảy hàng xóm", "phone": "0912223344", "tier": "RETAIL", "note": "Khách quen hay mua lẻ & ghi nợ lặt vặt"},
    {"name": "Cô Lan tiểu thương", "phone": "0914445566", "tier": "RETAIL", "note": "Khách lẻ mua tiền mặt / chuyển khoản"},
    {"name": "Chị Mai nội trợ", "phone": "0917778899", "tier": "RETAIL", "note": "Khách lẻ mua theo lạng / 500g"},
    {"name": "Anh Hùng gần chợ", "phone": "0918889900", "tier": "RETAIL", "note": "Khách lẻ mua nem nướng & ba rọi"},
]

PRODUCTS = [
    {"name": "Thịt ba rọi", "product_type": "RESALE", "default_unit": "kg", "min_quantity": 10.0, "init_buy": 115000, "init_sell": 145000},
    {"name": "Thịt nạc vai", "product_type": "RESALE", "default_unit": "kg", "min_quantity": 10.0, "init_buy": 105000, "init_sell": 130000},
    {"name": "Sườn non", "product_type": "RESALE", "default_unit": "kg", "min_quantity": 8.0, "init_buy": 140000, "init_sell": 175000},
    {"name": "Xương ống", "product_type": "RESALE", "default_unit": "kg", "min_quantity": 10.0, "init_buy": 55000, "init_sell": 75000},
    {"name": "Thịt mông xay", "product_type": "RAW_MATERIAL", "default_unit": "kg", "min_quantity": 8.0, "init_buy": 95000, "init_sell": 95000},
    {"name": "Mỡ heo", "product_type": "RAW_MATERIAL", "default_unit": "kg", "min_quantity": 4.0, "init_buy": 45000, "init_sell": 45000},
    {
        "name": "Gia vị ướp",
        "product_type": "RAW_MATERIAL",
        "default_unit": "g",
        "min_quantity": 1000.0,
        "init_buy": 100,
        "init_sell": 100,
        "extra_units": [{"unit_name": "gói", "factor": 500}],
    },
    {"name": "Chả lụa nhà làm", "product_type": "FINISHED_GOOD", "default_unit": "kg", "min_quantity": 0.0, "init_buy": 0, "init_sell": 180000},
    {"name": "Nem nướng nhà làm", "product_type": "FINISHED_GOOD", "default_unit": "kg", "min_quantity": 0.0, "init_buy": 0, "init_sell": 190000},
]

PRODUCT_MAP = {p["name"]: p for p in PRODUCTS}

BOMS = {
    "Chả lụa nhà làm": [
        {"material": "Thịt mông xay", "quantity_per_unit": D("0.8"), "unit": "kg"},
        {"material": "Mỡ heo", "quantity_per_unit": D("0.2"), "unit": "kg"},
        {"material": "Gia vị ướp", "quantity_per_unit": D("50"), "unit": "g"},
    ],
    "Nem nướng nhà làm": [
        {"material": "Thịt mông xay", "quantity_per_unit": D("0.9"), "unit": "kg"},
        {"material": "Mỡ heo", "quantity_per_unit": D("0.1"), "unit": "kg"},
        {"material": "Gia vị ướp", "quantity_per_unit": D("40"), "unit": "g"},
    ],
}

# Lịch biến động giá theo ngày
PRICE_EVENTS: dict[int, dict[str, Any]] = {
    4: {
        "title": "Tăng giá heo hơi đợt 1 (Ngày 4)",
        "buy_updates": {"Thịt ba rọi": 130000, "Thịt nạc vai": 115000, "Thịt mông xay": 108000},
        "sell_updates": {"Thịt ba rọi": 160000, "Thịt nạc vai": 145000},
    },
    5: {
        "title": "Tăng giá đợt 2: Sườn non & Thành phẩm chế biến (Ngày 5)",
        "buy_updates": {"Sườn non": 155000},
        "sell_updates": {"Sườn non": 190000, "Chả lụa nhà làm": 200000, "Nem nướng nhà làm": 210000},
    },
}

EXPENSE_TEMPLATES = [
    ("Tiền đá ướp thịt buổi sáng", (40000, 70000)),
    ("Mua túi nilon và dây buộc hàng", (60000, 120000)),
    ("Tiền điện tủ đông và máy xay thịt", (120000, 220000)),
    ("Mua than hoa nướng nem và lá chuối gói chả", (90000, 180000)),
    ("Tiền thuê xe chở thịt từ lò mổ", (80000, 150000)),
    ("Tiền thuê mặt bằng sạp chợ", (100000, 200000)),
    ("Tiền công người phụ băm gói thịt", (150000, 250000)),
    ("Tiền xà phòng rửa sạp và gửi xe", (50000, 100000)),
]

RESALE_NAMES = ["Thịt ba rọi", "Thịt nạc vai", "Sườn non", "Xương ống"]
FINISHED_NAMES = ["Chả lụa nhà làm", "Nem nướng nhà làm"]
WHOLESALE_CUSTOMERS = [c["name"] for c in CUSTOMERS if c["tier"] == "WHOLESALE"]
RETAIL_CUSTOMERS = [c["name"] for c in CUSTOMERS if c["tier"] == "RETAIL"]


def fmt_k(amount: int) -> str:
    if amount % 1000 == 0:
        return f"{amount // 1000}k"
    return f"{amount:,}đ".replace(",", ".")


def generate_dataset(tx_per_day: int = 200, seed: int = 42, start_date: str = "2026-11-23") -> dict[str, Any]:
    rng = random.Random(seed)
    base_date = datetime.strptime(start_date, "%Y-%m-%d")

    state = LedgerState(
        stock={p["name"]: D("0") for p in PRODUCTS},
        buy_price={p["name"]: p["init_buy"] for p in PRODUCTS},
        sell_price={p["name"]: p["init_sell"] for p in PRODUCTS},
    )

    days_output: list[dict[str, Any]] = []
    all_transactions: list[dict[str, Any]] = []
    global_tx_counter = 0

    for day in range(1, 8):
        day_dt = base_date + timedelta(days=day - 1)
        day_str = day_dt.strftime("%Y-%m-%d")
        closing_time_initial = "18:00:00"
        closing_time_final = "20:00:00" if day == 6 else ("18:30:00" if day == 4 else "18:00:00")

        # Áp dụng biến động giá đầu ngày nếu có (Ngày 4, Ngày 5)
        price_event = PRICE_EVENTS.get(day)
        if price_event:
            for pname, new_buy in price_event["buy_updates"].items():
                state.buy_price[pname] = new_buy
            for pname, new_sell in price_event["sell_updates"].items():
                state.sell_price[pname] = new_sell

        day_txs: list[dict[str, Any]] = []
        intent_counts: dict[str, int] = {
            "mua_hang": 0,
            "ban_hang": 0,
            "chi_phi": 0,
            "khach_ghi_no": 0,
            "thu_no_khach": 0,
            "ghi_no_nha_cung_cap": 0,
            "tra_no_nha_cung_cap": 0,
        }
        payment_counts: dict[str, int] = {"PAID": 0, "PARTIAL": 0, "PENDING": 0}

        # Chỉ tiêu trong ngày
        total_sales = 0
        total_purchase = 0
        total_expense = 0
        total_cash_in = 0
        total_cash_out = 0
        customer_debt_collected = 0
        supplier_debt_paid = 0

        # Phân bổ chuẩn ~200 giao dịch/ngày:
        # - 7 mua_hang (sáng sớm 04:30-05:50, đảm bảo đủ kho cho cả ngày)
        # - 6 chi_phi
        # - 2 khach_ghi_no (nợ tiền thuần không kèm hàng)
        # - 1 ghi_no_nha_cung_cap (nợ tiền thuần không kèm hàng)
        # - 7 thu_no_khach (FIFO)
        # - 3 tra_no_nha_cung_cap (FIFO)
        # - phần còn lại (~174) là ban_hang (gồm RESALE + FINISHED_GOOD BOM + PAID/PARTIAL/PENDING)
        n_buy = 7
        n_expense = 6
        n_cust_pure_debt = 2
        n_supp_pure_debt = 1
        n_collect_debt = 7
        n_pay_supp_debt = 3
        n_sell = max(20, tx_per_day - (n_buy + n_expense + n_cust_pure_debt + n_supp_pure_debt + n_collect_debt + n_pay_supp_debt))

        def record_tx(
            ts: datetime,
            intent: str,
            payment_status: str,
            counterparty_type: str | None,
            counterparty_name: str | None,
            utterance_vi: str,
            items: list[dict[str, Any]],
            total_amount: int,
            amount_paid: int,
            debt_delta: int,
            extra: dict[str, Any] | None = None,
        ) -> dict[str, Any]:
            nonlocal global_tx_counter
            global_tx_counter += 1
            tx_id = f"D{day}-TX{len(day_txs) + 1:03d}"
            intent_counts[intent] += 1
            if payment_status in payment_counts:
                payment_counts[payment_status] += 1
            rec = {
                "tx_id": tx_id,
                "global_seq": global_tx_counter,
                "day": day,
                "date": day_str,
                "timestamp": ts.strftime("%Y-%m-%dT%H:%M:%S"),
                "intent": intent,
                "payment_status": payment_status,
                "counterparty_type": counterparty_type,
                "counterparty_name": counterparty_name,
                "utterance_vi": utterance_vi,
                "items": items,
                "total_amount": total_amount,
                "amount_paid": amount_paid,
                "debt_delta": debt_delta,
                "price_regime": f"POST_HIKE_D{4 if day == 4 else 5}" if day >= 4 else "BASE_PRICE",
                **(extra or {}),
            }
            day_txs.append(rec)
            all_transactions.append(rec)
            return rec

        # ------------------------------------------------------------------
        # 1) NHẬP HÀNG SÁNG SỚM (04:30 - 05:50): 7 giao dịch mua_hang
        # Nhập bù theo tồn kho thực tế đầu ngày (target opening stock) giống bà bán thịt
        # đi lò mổ mỗi sáng: đủ bán ~174 đơn/ngày, không tồn đọng ứ hàng, có lãi thực tế!
        # ------------------------------------------------------------------
        buy_targets = [
            # (tên SP, tồn mục tiêu đầu ngày theo đơn vị nhập, đơn vị nhập, NCC, chế độ thanh toán)
            ("Thịt ba rọi", D("95"), "kg", "Lò mổ Út Tám", "PAID"),
            ("Thịt nạc vai", D("85"), "kg", "Lò mổ Út Tám", "PAID"),
            ("Sườn non", D("65"), "kg", "Lò mổ Út Tám" if day < 4 else "Trại heo Hai Lúa", "PENDING"),
            ("Xương ống", D("75"), "kg", "Trại heo Hai Lúa" if day >= 4 else "Lò mổ Út Tám", "PAID"),
            ("Thịt mông xay", D("65"), "kg", "Lò mổ Út Tám", "PARTIAL"),
            ("Mỡ heo", D("18"), "kg", "Lò mổ Út Tám", "PAID"),
            ("Gia vị ướp", D("10"), "gói", "Đại lý gia vị Cô Tư", "PAID" if day % 2 == 1 else "PENDING"),
        ]
        # Ngày 7 (Chủ Nhật) nhập ít hơn (65%) để xả sạch hàng cuối tuần
        day_scale = D("0.65") if day == 7 else D("1.0")

        for idx, (pname, target_qty, unit, supplier, pay_mode) in enumerate(buy_targets):
            ts = day_dt.replace(hour=4, minute=30, second=0) + timedelta(minutes=idx * 11 + rng.randint(0, 4))
            scaled_target = target_qty * day_scale
            if pname == "Gia vị ướp":
                current_in_buy_unit = state.stock[pname] / D("500")
                min_order = D("2")
            else:
                current_in_buy_unit = state.stock[pname]
                min_order = D("5")
            need = max(min_order, scaled_target - current_in_buy_unit)
            qty = need.quantize(D("1"), rounding=ROUND_HALF_UP)
            if pname == "Gia vị ướp":
                # 1 gói = 500g
                stock_delta = qty * D("500")
                unit_price_display = state.buy_price[pname] * 500
                total_amt = money(qty * D(unit_price_display))
            else:
                stock_delta = qty
                unit_price_display = state.buy_price[pname]
                total_amt = money(qty * D(unit_price_display))

            state.stock[pname] += stock_delta
            total_purchase += total_amt

            if pay_mode == "PAID":
                paid_amt = total_amt
                debt_amt = 0
                pay_phrase = "trả tiền mặt" if idx % 2 == 0 else "chuyển khoản"
            elif pay_mode == "PENDING":
                paid_amt = 0
                debt_amt = total_amt
                pay_phrase = "ghi nợ nhà cung cấp"
            else:  # PARTIAL
                paid_amt = money(D(total_amt) * D("0.5"))
                debt_amt = total_amt - paid_amt
                pay_phrase = f"trả trước {fmt_k(paid_amt)} còn lại ghi nợ"

            total_cash_out += paid_amt
            utterance = f"Nhập {int(qty)} {unit} {pname.lower()} giá {fmt_k(unit_price_display)} của {supplier}, {pay_phrase}"
            rec = record_tx(
                ts=ts,
                intent="mua_hang",
                payment_status=pay_mode,
                counterparty_type="SUPPLIER",
                counterparty_name=supplier,
                utterance_vi=utterance,
                items=[
                    {
                        "product_name": pname,
                        "product_type": PRODUCT_MAP[pname]["product_type"],
                        "quantity": float(qty),
                        "unit": unit,
                        "stock_delta": float(stock_delta),
                        "stock_unit": PRODUCT_MAP[pname]["default_unit"],
                        "unit_price": unit_price_display,
                        "subtotal": total_amt,
                    }
                ],
                total_amount=total_amt,
                amount_paid=paid_amt,
                debt_delta=debt_amt,
            )
            if debt_amt > 0:
                d_entry = state.add_debt(day, rec["timestamp"], supplier, "PAYABLE", debt_amt, rec["tx_id"])
                rec["debt_ref"] = d_entry.debt_ref

        # ------------------------------------------------------------------
        # 2) GHI NỢ NCC THUẦN (1 giao dịch/ngày lúc ~06:05)
        # ------------------------------------------------------------------
        ts_supp_debt = day_dt.replace(hour=6, minute=5, second=rng.randint(0, 50))
        supp_pure = "Đại lý gia vị Cô Tư" if day % 2 == 1 else "Trại heo Hai Lúa"
        supp_debt_amt = rng.choice([150000, 200000, 250000, 300000])
        rec = record_tx(
            ts=ts_supp_debt,
            intent="ghi_no_nha_cung_cap",
            payment_status="PENDING",
            counterparty_type="SUPPLIER",
            counterparty_name=supp_pure,
            utterance_vi=f"Ghi nợ {supp_pure} {fmt_k(supp_debt_amt)} tiền cọc khay và phí giao hàng sáng sớm",
            items=[],
            total_amount=supp_debt_amt,
            amount_paid=0,
            debt_delta=supp_debt_amt,
        )
        d_entry = state.add_debt(day, rec["timestamp"], supp_pure, "PAYABLE", supp_debt_amt, rec["tx_id"])
        rec["debt_ref"] = d_entry.debt_ref

        # ------------------------------------------------------------------
        # 3) TẠO LỊCH BÁN HÀNG + CÔNG NỢ + CHI PHÍ TRONG NGÀY (06:15 - 17:45)
        # ------------------------------------------------------------------
        # Ngày 6: dành riêng 2 giao dịch cuối cùng cho mốc 19:30 & 19:35 (phát sinh sau giờ chốt 18:00!)
        normal_sell_count = n_sell - 1 if day == 6 else n_sell
        normal_collect_count = n_collect_debt - 1 if day == 6 else n_collect_debt

        # Tạo danh sách slot sự kiện trong khung 06:15 -> 17:45 (690 phút)
        event_slots: list[str] = (
            ["ban_hang"] * normal_sell_count
            + ["chi_phi"] * n_expense
            + ["khach_ghi_no"] * n_cust_pure_debt
            + ["thu_no_khach"] * normal_collect_count
            + ["tra_no_nha_cung_cap"] * n_pay_supp_debt
        )
        rng.shuffle(event_slots)

        # Đảm bảo thu_no_khach không đứng trước khi khách có nợ ở Ngày 1
        if day == 1:
            early = [e for e in event_slots[:30] if e != "thu_no_khach"]
            moved_collects = [e for e in event_slots[:30] if e == "thu_no_khach"]
            event_slots = early + event_slots[30:] + moved_collects

        start_min = 6 * 60 + 15  # 06:15
        end_min = 17 * 60 + 45   # 17:45
        step_sec = int(((end_min - start_min) * 60) / max(1, len(event_slots)))

        for i, ev in enumerate(event_slots):
            offset_sec = i * step_sec + rng.randint(0, max(1, step_sec - 10))
            ts = day_dt.replace(hour=0, minute=0, second=0) + timedelta(minutes=start_min, seconds=offset_sec)

            if ev == "ban_hang":
                # ~74% bán RESALE, ~26% bán FINISHED_GOOD (tự chế biến có BOM)
                is_finished = rng.random() < 0.26
                is_wholesale = rng.random() < 0.28
                cust_name = rng.choice(WHOLESALE_CUSTOMERS if is_wholesale else RETAIL_CUSTOMERS)

                if is_finished:
                    pname = rng.choice(FINISHED_NAMES)
                    qty = D(str(rng.choice([1, 1.5, 2, 3, 4] if is_wholesale else [0.5, 1, 1.5, 2])))
                    unit_spoken = "kg"
                    qty_spoken = float(qty)
                    bom_deductions = []
                    for b in BOMS[pname]:
                        need = b["quantity_per_unit"] * qty
                        avail = state.stock[b["material"]]
                        actual_deduct = min(avail, need)  # MADE_TO_ORDER: không âm kho
                        state.stock[b["material"]] = avail - actual_deduct
                        bom_deductions.append(
                            {
                                "material": b["material"],
                                "required": qty_round(need),
                                "deducted": qty_round(actual_deduct),
                                "unit": b["unit"],
                            }
                        )
                    catalog_price = state.sell_price[pname]
                    actual_unit_price = catalog_price
                    price_override_note = None
                    if day == 7 and rng.random() < 0.35:
                        actual_unit_price = catalog_price - 10000
                        price_override_note = "Xả hàng cuối tuần"
                    total_amt = money(qty * D(actual_unit_price))
                    items_list = [
                        {
                            "product_name": pname,
                            "product_type": "FINISHED_GOOD",
                            "quantity": qty_spoken,
                            "unit": unit_spoken,
                            "unit_price": actual_unit_price,
                            "subtotal": total_amt,
                            "bom_deductions": bom_deductions,
                        }
                    ]
                else:
                    # Chọn RESALE còn đủ hàng
                    candidates = [p for p in RESALE_NAMES if state.stock[p] >= D("1")]
                    if not candidates:
                        # Fallback sang FINISHED_GOOD nếu RESALE tạm cạn
                        pname = rng.choice(FINISHED_NAMES)
                        qty = D("1")
                        actual_unit_price = state.sell_price[pname]
                        total_amt = money(qty * D(actual_unit_price))
                        unit_spoken = "kg"
                        qty_spoken = 1.0
                        price_override_note = None
                        items_list = [
                            {
                                "product_name": pname,
                                "product_type": "FINISHED_GOOD",
                                "quantity": 1.0,
                                "unit": "kg",
                                "unit_price": actual_unit_price,
                                "subtotal": total_amt,
                            }
                        ]
                    else:
                        pname = rng.choice(candidates)
                        max_avail = state.stock[pname]
                        if is_wholesale:
                            desired = D(str(rng.choice([2, 3, 4, 5])))
                        else:
                            desired = D(str(rng.choice([0.3, 0.5, 0.8, 1, 1.5, 2])))
                        qty = min(desired, max_avail).quantize(D("0.1"), rounding=ROUND_HALF_UP)
                        if qty <= 0:
                            qty = D("0.5") if max_avail >= D("0.5") else max_avail
                        state.stock[pname] -= qty

                        # Test quy đổi đơn vị gam/lạng cho khách lẻ
                        if not is_wholesale and qty == D("0.5") and rng.random() < 0.45:
                            unit_spoken = rng.choice(["gam", "lạng"])
                            qty_spoken = 500 if unit_spoken == "gam" else 5
                        else:
                            unit_spoken = "kg"
                            qty_spoken = float(qty)

                        catalog_price = state.sell_price[pname]
                        actual_unit_price = catalog_price
                        price_override_note = None
                        if day >= 4 and is_wholesale and rng.random() < 0.25:
                            actual_unit_price = catalog_price - 5000
                            price_override_note = "Giá ưu đãi khách sỉ sau tăng giá"
                        elif day == 7 and rng.random() < 0.4:
                            actual_unit_price = catalog_price - 5000
                            price_override_note = "Xả hàng cuối tuần"

                        total_amt = money(qty * D(actual_unit_price))
                        items_list = [
                            {
                                "product_name": pname,
                                "product_type": "RESALE",
                                "quantity": qty_spoken,
                                "unit": unit_spoken,
                                "stock_delta": -float(qty),
                                "stock_unit": "kg",
                                "unit_price": actual_unit_price,
                                "subtotal": total_amt,
                            }
                        ]

                # Xác định trạng thái thanh toán (PAID ~82%, PENDING ~11%, PARTIAL ~7%)
                r_pay = rng.random()
                if is_wholesale and r_pay < 0.22:
                    pay_mode = "PENDING"
                    paid_amt = 0
                    debt_amt = total_amt
                    pay_phrase = "ghi nợ"
                elif is_wholesale and r_pay < 0.34:
                    pay_mode = "PARTIAL"
                    paid_amt = money(D(total_amt) * D("0.5"))
                    debt_amt = total_amt - paid_amt
                    pay_phrase = f"trả trước một nửa ({fmt_k(paid_amt)}), còn lại ghi sổ"
                elif not is_wholesale and cust_name == "Bà Bảy hàng xóm" and r_pay < 0.25:
                    pay_mode = "PENDING"
                    paid_amt = 0
                    debt_amt = total_amt
                    pay_phrase = "bán chịu"
                else:
                    pay_mode = "PAID"
                    paid_amt = total_amt
                    debt_amt = 0
                    pay_phrase = "tiền mặt" if rng.random() < 0.65 else "chuyển khoản"

                total_sales += total_amt
                total_cash_in += paid_amt

                qty_text = f"{int(qty_spoken)}" if float(qty_spoken).is_integer() else f"{qty_spoken}"
                price_part = f" giá {fmt_k(actual_unit_price)}" if price_override_note else ""
                utterance = f"Bán {qty_text} {unit_spoken} {pname.lower()}{price_part} cho {cust_name}, {pay_phrase}"

                rec = record_tx(
                    ts=ts,
                    intent="ban_hang",
                    payment_status=pay_mode,
                    counterparty_type="CUSTOMER",
                    counterparty_name=cust_name,
                    utterance_vi=utterance,
                    items=items_list,
                    total_amount=total_amt,
                    amount_paid=paid_amt,
                    debt_delta=debt_amt,
                    extra={"price_note": price_override_note} if price_override_note else None,
                )
                if debt_amt > 0:
                    d_entry = state.add_debt(day, rec["timestamp"], cust_name, "RECEIVABLE", debt_amt, rec["tx_id"])
                    rec["debt_ref"] = d_entry.debt_ref

            elif ev == "chi_phi":
                desc, (lo, hi) = rng.choice(EXPENSE_TEMPLATES)
                amt = rng.randrange(lo, hi + 1, 10000)
                total_expense += amt
                total_cash_out += amt
                record_tx(
                    ts=ts,
                    intent="chi_phi",
                    payment_status="PAID",
                    counterparty_type=None,
                    counterparty_name=None,
                    utterance_vi=f"Chi {fmt_k(amt)} {desc.lower()}",
                    items=[],
                    total_amount=amt,
                    amount_paid=amt,
                    debt_delta=0,
                    extra={"expense_description": desc},
                )

            elif ev == "khach_ghi_no":
                cust_name = rng.choice(["Bà Bảy hàng xóm", "Quán cơm Chị Hoa", "Quán bún Anh Tuấn"])
                amt = rng.choice([100000, 150000, 200000, 300000])
                rec = record_tx(
                    ts=ts,
                    intent="khach_ghi_no",
                    payment_status="PENDING",
                    counterparty_type="CUSTOMER",
                    counterparty_name=cust_name,
                    utterance_vi=f"Ghi nợ {cust_name} {fmt_k(amt)} tiền mượn lẻ không lấy hàng",
                    items=[],
                    total_amount=amt,
                    amount_paid=0,
                    debt_delta=amt,
                )
                d_entry = state.add_debt(day, rec["timestamp"], cust_name, "RECEIVABLE", amt, rec["tx_id"])
                rec["debt_ref"] = d_entry.debt_ref

            elif ev == "thu_no_khach":
                debtors = [c["name"] for c in CUSTOMERS if state.outstanding(c["name"], "RECEIVABLE") > 0]
                if debtors:
                    cust_name = rng.choice(debtors)
                    owed = state.outstanding(cust_name, "RECEIVABLE")
                    # Ngày 7 ưu tiên tất toán nhiều hơn
                    if day == 7 or owed <= 300000 or rng.random() < 0.35:
                        pay_req = owed
                    else:
                        pay_req = max(100000, (owed // 2 // 10000) * 10000)
                    paid_amt, allocs = state.pay_fifo(cust_name, "RECEIVABLE", pay_req)
                    customer_debt_collected += paid_amt
                    total_cash_in += paid_amt
                    method = "chuyển khoản" if rng.random() < 0.5 else "tiền mặt"
                    record_tx(
                        ts=ts,
                        intent="thu_no_khach",
                        payment_status="PAID",
                        counterparty_type="CUSTOMER",
                        counterparty_name=cust_name,
                        utterance_vi=f"{cust_name} trả nợ {fmt_k(paid_amt)} {method}",
                        items=[],
                        total_amount=paid_amt,
                        amount_paid=paid_amt,
                        debt_delta=-paid_amt,
                        extra={"fifo_allocations": allocs},
                    )
                else:
                    # Nếu chưa có ai nợ thì chuyển thành 1 đơn bán lẻ PAID để giữ đúng tổng số giao dịch
                    pname = "Xương ống"
                    qty = D("1")
                    if state.stock[pname] >= qty:
                        state.stock[pname] -= qty
                    amt = state.sell_price[pname]
                    total_sales += amt
                    total_cash_in += amt
                    record_tx(
                        ts=ts,
                        intent="ban_hang",
                        payment_status="PAID",
                        counterparty_type="CUSTOMER",
                        counterparty_name="Cô Lan tiểu thương",
                        utterance_vi=f"Bán 1 kg xương ống cho Cô Lan tiểu thương, tiền mặt",
                        items=[{"product_name": pname, "product_type": "RESALE", "quantity": 1.0, "unit": "kg", "stock_delta": -1.0, "stock_unit": "kg", "unit_price": amt, "subtotal": amt}],
                        total_amount=amt,
                        amount_paid=amt,
                        debt_delta=0,
                    )

            elif ev == "tra_no_nha_cung_cap":
                creditors = [s["name"] for s in SUPPLIERS if state.outstanding(s["name"], "PAYABLE") > 0]
                if creditors:
                    supp_name = rng.choice(creditors)
                    owed = state.outstanding(supp_name, "PAYABLE")
                    if owed <= 500000 or rng.random() < 0.35:
                        pay_req = owed
                    else:
                        pay_req = max(200000, (owed // 2 // 50000) * 50000)
                    paid_amt, allocs = state.pay_fifo(supp_name, "PAYABLE", pay_req)
                    supplier_debt_paid += paid_amt
                    total_cash_out += paid_amt
                    method = "chuyển khoản" if rng.random() < 0.6 else "tiền mặt"
                    record_tx(
                        ts=ts,
                        intent="tra_no_nha_cung_cap",
                        payment_status="PAID",
                        counterparty_type="SUPPLIER",
                        counterparty_name=supp_name,
                        utterance_vi=f"Trả nợ {supp_name} {fmt_k(paid_amt)} {method}",
                        items=[],
                        total_amount=paid_amt,
                        amount_paid=paid_amt,
                        debt_delta=-paid_amt,
                        extra={"fifo_allocations": allocs},
                    )
                else:
                    amt = 50000
                    total_expense += amt
                    total_cash_out += amt
                    record_tx(
                        ts=ts,
                        intent="chi_phi",
                        payment_status="PAID",
                        counterparty_type=None,
                        counterparty_name=None,
                        utterance_vi="Chi 50k mua thêm đá ướp thịt buổi chiều",
                        items=[],
                        total_amount=amt,
                        amount_paid=amt,
                        debt_delta=0,
                    )

        # ------------------------------------------------------------------
        # 4) NGÀY 6: 2 GIAO DỊCH MUỘN SAU GIỜ CHỐT SỔ LẦN 1 (18:00)
        # ------------------------------------------------------------------
        day6_initial_snapshot = None
        if day == 6:
            day6_initial_snapshot = {
                "closed_at_first": f"{day_str}T{closing_time_initial}",
                "transaction_count_before_late": len(day_txs),
                "total_sales_before_late": total_sales,
                "customer_debt_collected_before_late": customer_debt_collected,
            }
            # Late TX 1: 19:30 bán 4 kg Xương ống cho Anh Tuấn
            ts_late1 = day_dt.replace(hour=19, minute=30, second=0)
            late_qty = min(D("4"), state.stock["Xương ống"])
            state.stock["Xương ống"] -= late_qty
            late_amt = money(late_qty * D(state.sell_price["Xương ống"]))
            total_sales += late_amt
            total_cash_in += late_amt
            record_tx(
                ts=ts_late1,
                intent="ban_hang",
                payment_status="PAID",
                counterparty_type="CUSTOMER",
                counterparty_name="Quán bún Anh Tuấn",
                utterance_vi=f"Bán {float(late_qty):g} kg xương ống cho Quán bún Anh Tuấn, tiền mặt",
                items=[{"product_name": "Xương ống", "product_type": "RESALE", "quantity": float(late_qty), "unit": "kg", "stock_delta": -float(late_qty), "stock_unit": "kg", "unit_price": state.sell_price["Xương ống"], "subtotal": late_amt}],
                total_amount=late_amt,
                amount_paid=late_amt,
                debt_delta=0,
                extra={"is_late_after_first_closing": True},
            )
            # Late TX 2: 19:35 thu nợ khách hàng
            ts_late2 = day_dt.replace(hour=19, minute=35, second=0)
            debtors = [c["name"] for c in CUSTOMERS if state.outstanding(c["name"], "RECEIVABLE") > 0]
            late_cust = debtors[0] if debtors else "Quán cơm Chị Hoa"
            owed = state.outstanding(late_cust, "RECEIVABLE")
            late_pay = min(owed, 300000) if owed > 0 else 0
            if late_pay > 0:
                paid_amt, allocs = state.pay_fifo(late_cust, "RECEIVABLE", late_pay)
                customer_debt_collected += paid_amt
                total_cash_in += paid_amt
                record_tx(
                    ts=ts_late2,
                    intent="thu_no_khach",
                    payment_status="PAID",
                    counterparty_type="CUSTOMER",
                    counterparty_name=late_cust,
                    utterance_vi=f"{late_cust} trả nợ muộn {fmt_k(paid_amt)} chuyển khoản",
                    items=[],
                    total_amount=paid_amt,
                    amount_paid=paid_amt,
                    debt_delta=-paid_amt,
                    extra={"is_late_after_first_closing": True, "fifo_allocations": allocs},
                )

        # ------------------------------------------------------------------
        # 5) NGÀY 7: KIỂM KHO HAO HỤT (DAMAGE) CUỐI TUẦN
        # ------------------------------------------------------------------
        inventory_check_event = None
        if day == 7 and state.stock["Thịt ba rọi"] >= D("1.5"):
            before_qty = state.stock["Thịt ba rọi"]
            damage_qty = D("1.0")
            state.stock["Thịt ba rọi"] -= damage_qty
            inventory_check_event = {
                "timestamp": f"{day_str}T17:50:00",
                "endpoint": "POST /products/{ba_roi_id}/inventory-check",
                "product_name": "Thịt ba rọi",
                "book_quantity": qty_round(before_qty),
                "actual_quantity": qty_round(state.stock["Thịt ba rọi"]),
                "reason": "DAMAGE",
                "note": "Hao hụt lọc mỡ & thịt dư cuối tuần",
            }

        # ------------------------------------------------------------------
        # 6) EDGE CASES NGHIỆP VỤ (CHẠY TEST PHẢI FAIL, KHÔNG GHI SỔ)
        # ------------------------------------------------------------------
        edge_cases = [
            {
                "case_id": f"D{day}-EDGE-RAW",
                "utterance_vi": "Bán 2 kg thịt mông xay cho Cô Lan tiểu thương",
                "expected_status": "error",
                "expected_error_code": "cannot_sell_raw_material",
                "reason": "RAW_MATERIAL không được bán trực tiếp",
            },
            {
                "case_id": f"D{day}-EDGE-OOS",
                "utterance_vi": f"Bán {int(state.stock['Sườn non']) + 50} kg sườn non cho Quán cơm Chị Hoa",
                "expected_status": "error",
                "expected_error_code": "INSUFFICIENT_STOCK",
                "reason": "RESALE bán vượt tồn kho phải bị chặn",
            },
        ]

        # Sắp xếp giao dịch theo thời gian trong ngày
        day_txs.sort(key=lambda x: x["timestamp"])

        day_summary = {
            "day": day,
            "date": day_str,
            "price_event": price_event,
            "closing_schedule": {
                "period_type": "DAY",
                "date": day_str,
                "first_closing_time": f"{day_str}T{closing_time_initial}",
                "final_closing_time": f"{day_str}T{closing_time_final}",
                "reopen_and_reclose": day == 6,
                "day6_before_reclose": day6_initial_snapshot,
            },
            "transaction_count": len(day_txs),
            "intent_counts": intent_counts,
            "payment_status_counts": payment_counts,
            "expected_closing": {
                "total_sales": total_sales,
                "total_purchase": total_purchase,
                "total_expense": total_expense,
                "customer_debt_collected": customer_debt_collected,
                "supplier_debt_paid": supplier_debt_paid,
                "total_cash_in": total_cash_in,
                "total_cash_out": total_cash_out,
                "ending_receivable": state.total_outstanding("RECEIVABLE"),
                "ending_payable": state.total_outstanding("PAYABLE"),
            },
            "ending_stock": {k: qty_round(v) for k, v in state.stock.items()},
            "ending_customer_debts": {
                c["name"]: state.outstanding(c["name"], "RECEIVABLE")
                for c in CUSTOMERS
                if state.outstanding(c["name"], "RECEIVABLE") > 0
            },
            "ending_supplier_debts": {
                s["name"]: state.outstanding(s["name"], "PAYABLE")
                for s in SUPPLIERS
                if state.outstanding(s["name"], "PAYABLE") > 0
            },
            "inventory_check_event": inventory_check_event,
            "edge_cases": edge_cases,
            "transactions": day_txs,
        }
        days_output.append(day_summary)

    # Tổng hợp 7 ngày
    grand_totals = {
        "total_days": 7,
        "total_transactions": len(all_transactions),
        "total_sales": sum(d["expected_closing"]["total_sales"] for d in days_output),
        "total_purchase": sum(d["expected_closing"]["total_purchase"] for d in days_output),
        "total_expense": sum(d["expected_closing"]["total_expense"] for d in days_output),
        "total_customer_debt_collected": sum(d["expected_closing"]["customer_debt_collected"] for d in days_output),
        "total_supplier_debt_paid": sum(d["expected_closing"]["supplier_debt_paid"] for d in days_output),
        "final_receivable": state.total_outstanding("RECEIVABLE"),
        "final_payable": state.total_outstanding("PAYABLE"),
        "intent_totals": {
            k: sum(d["intent_counts"][k] for d in days_output)
            for k in days_output[0]["intent_counts"]
        },
    }

    return {
        "metadata": {
            "project": "VoiceCashBook",
            "version": "v1.2",
            "persona": "Cô Ba Thịt Tươi (Bà bán thịt)",
            "business_type": "PRODUCER",
            "seed": seed,
            "target_tx_per_day": tx_per_day,
            "date_range": f"{start_date} -> {(base_date + timedelta(days=6)).strftime('%Y-%m-%d')}",
            "generated_at": datetime.now().isoformat(timespec="seconds"),
        },
        "setup": {
            "suppliers": SUPPLIERS,
            "customers": CUSTOMERS,
            "products": PRODUCTS,
            "boms": {
                fg: [
                    {"material": b["material"], "quantity_per_unit": float(b["quantity_per_unit"]), "unit": b["unit"]}
                    for b in mats
                ]
                for fg, mats in BOMS.items()
            },
            "price_events": PRICE_EVENTS,
        },
        "grand_totals": grand_totals,
        "days": days_output,
    }


def export_files(data: dict[str, Any], out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Full JSON dataset
    json_path = out_dir / "dataset_7days_1400tx.json"
    json_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    # 2. Flat CSV of all transactions (UTF-8-SIG for Excel Vietnamese)
    tx_csv = out_dir / "transactions_1400.csv"
    with tx_csv.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow([
            "global_seq", "tx_id", "day", "date", "timestamp", "intent",
            "payment_status", "counterparty_type", "counterparty_name",
            "utterance_vi", "items_summary", "total_amount", "amount_paid",
            "debt_delta", "price_regime", "is_late_after_first_closing",
        ])
        for d in data["days"]:
            for tx in d["transactions"]:
                items_str = "; ".join(
                    f"{it['product_name']} x{it['quantity']} {it['unit']} @{it['unit_price']}"
                    for it in tx["items"]
                )
                writer.writerow([
                    tx["global_seq"], tx["tx_id"], tx["day"], tx["date"], tx["timestamp"],
                    tx["intent"], tx["payment_status"], tx["counterparty_type"] or "",
                    tx["counterparty_name"] or "", tx["utterance_vi"], items_str,
                    tx["total_amount"], tx["amount_paid"], tx["debt_delta"],
                    tx["price_regime"], tx.get("is_late_after_first_closing", False),
                ])

    # 3. Daily closing summary CSV
    close_csv = out_dir / "daily_closing_summary.csv"
    with close_csv.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.writer(f)
        writer.writerow([
            "day", "date", "closing_time", "tx_count", "ban_hang", "mua_hang",
            "chi_phi", "khach_ghi_no", "thu_no_khach", "ghi_no_ncc", "tra_no_ncc",
            "total_sales", "total_purchase", "total_expense",
            "customer_debt_collected", "supplier_debt_paid",
            "ending_receivable", "ending_payable", "price_event",
        ])
        for d in data["days"]:
            ic = d["intent_counts"]
            ec = d["expected_closing"]
            writer.writerow([
                d["day"], d["date"], d["closing_schedule"]["final_closing_time"],
                d["transaction_count"], ic["ban_hang"], ic["mua_hang"], ic["chi_phi"],
                ic["khach_ghi_no"], ic["thu_no_khach"], ic["ghi_no_nha_cung_cap"],
                ic["tra_no_nha_cung_cap"], ec["total_sales"], ec["total_purchase"],
                ec["total_expense"], ec["customer_debt_collected"], ec["supplier_debt_paid"],
                ec["ending_receivable"], ec["ending_payable"],
                d["price_event"]["title"] if d["price_event"] else "",
            ])


def _fmt_vnd(amount: int) -> str:
    return f"{amount:,}đ".replace(",", ".")


def export_markdown(data: dict[str, Any], md_path: Path) -> None:
    """Xuất toàn bộ kịch bản & 1.400 giao dịch (7 ngày x 200 GD) ra file Markdown trong thư mục tests/."""
    md_path.parent.mkdir(parents=True, exist_ok=True)
    meta = data["metadata"]
    setup = data["setup"]
    gt = data["grand_totals"]

    lines: list[str] = [
        f"# Dataset & Kịch Bản Kiểm Thử 7 Ngày — {meta['project']} {meta['version'].upper()}",
        "",
        f"- **Nhân vật (Persona):** {meta['persona']}",
        f"- **Mô hình (`business_type`):** `{meta['business_type']}`",
        f"- **Khoảng thời gian:** `{meta['date_range']}` (7 ngày × {meta['target_tx_per_day']} giao dịch/ngày = **{gt['total_transactions']:,}** giao dịch)".replace(",", "."),
        f"- **Seed tái lập:** `{meta['seed']}` (sinh bởi `scripts/generate_butcher_7day_dataset.py`)",
        "",
        "---",
        "",
        "## 1. THIẾT LẬP DỮ LIỆU NỀN (SETUP NGÀY 0)",
        "",
        "### 1.1. Nhà cung cấp (`POST /suppliers`)",
        "| # | Tên nhà cung cấp | SĐT | Ghi chú |",
        "|---|---|---|---|",
    ]
    for idx, s in enumerate(setup["suppliers"], 1):
        lines.append(f"| {idx} | `{s['name']}` | `{s['phone']}` | {s['note']} |")

    lines += [
        "",
        "### 1.2. Khách hàng (`POST /customers`)",
        "| # | Tên khách hàng | SĐT | Nhóm | Ghi chú |",
        "|---|---|---|---|---|",
    ]
    for idx, c in enumerate(setup["customers"], 1):
        lines.append(f"| {idx} | `{c['name']}` | `{c['phone']}` | `{c['tier']}` | {c['note']} |")

    lines += [
        "",
        "### 1.3. Sản phẩm (`POST /products`) & Đơn vị quy đổi",
        "| # | Tên sản phẩm | Loại (`product_type`) | Đơn vị | Tồn tối thiểu | Giá nhập đầu | Giá bán đầu | Ghi chú / Quy đổi |",
        "|---|---|---|---|---:|---:|---:|---|",
    ]
    for idx, p in enumerate(setup["products"], 1):
        extra_note = ""
        if p.get("extra_units"):
            extra_note = ", ".join(f"1 {u['unit_name']} = {u['factor']} {p['default_unit']}" for u in p["extra_units"])
        elif p["product_type"] == "RAW_MATERIAL":
            extra_note = "Chặn bán trực tiếp (`cannot_sell_raw_material`)"
        elif p["product_type"] == "FINISHED_GOOD":
            extra_note = "Tự chế biến theo BOM (`MADE_TO_ORDER`)"
        lines.append(
            f"| {idx} | `{p['name']}` | `{p['product_type']}` | `{p['default_unit']}` | "
            f"{p['min_quantity']:g} | {_fmt_vnd(p['init_buy'])} | {_fmt_vnd(p['init_sell'])} | {extra_note} |"
        )

    lines += [
        "",
        "### 1.4. Định mức Nguyên vật liệu BOM (`PUT /products/{id}/bom`)",
    ]
    for fg, mats in setup["boms"].items():
        mat_str = " + ".join(f"`{m['quantity_per_unit']:g} {m['unit']}` {m['material']}" for m in mats)
        lines.append(f"- **`{fg}` (1 kg):** {mat_str}")

    lines += [
        "",
        "### 1.5. Lịch Biến Động Tăng Giá",
    ]
    for day_k, pe in setup["price_events"].items():
        buys = ", ".join(f"{k} → {_fmt_vnd(v)}" for k, v in pe["buy_updates"].items())
        sells = ", ".join(f"{k} → {_fmt_vnd(v)}" for k, v in pe["sell_updates"].items())
        lines.append(f"- **Ngày {day_k} — {pe['title']}:**")
        lines.append(f"  - Giá nhập mới: {buys}")
        lines.append(f"  - Giá bán mới (`PATCH /products/{{id}}`): {sells}")

    lines += [
        "",
        "---",
        "",
        "## 2. BẢNG ĐỐI SOÁT CHỐT SỔ 7 NGÀY (EXPECTED SNAPSHOT)",
        "",
        "| Ngày | Giờ chốt | Số GD | Doanh thu | Nhập hàng | Chi phí | Thu nợ KH | Trả nợ NCC | Phải thu cuối ngày | Phải trả cuối ngày |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for d in data["days"]:
        ec = d["expected_closing"]
        cs = d["closing_schedule"]
        close_label = f"{cs['first_closing_time'][11:16]} → **{cs['final_closing_time'][11:16]}**" if cs["reopen_and_reclose"] else cs["final_closing_time"][11:16]
        lines.append(
            f"| **Ngày {d['day']}** (`{d['date']}`) | {close_label} | {d['transaction_count']} | "
            f"{_fmt_vnd(ec['total_sales'])} | {_fmt_vnd(ec['total_purchase'])} | {_fmt_vnd(ec['total_expense'])} | "
            f"{_fmt_vnd(ec['customer_debt_collected'])} | {_fmt_vnd(ec['supplier_debt_paid'])} | "
            f"{_fmt_vnd(ec['ending_receivable'])} | {_fmt_vnd(ec['ending_payable'])} |"
        )
    lines.append(
        f"| **TỔNG 7 NGÀY** | — | **{gt['total_transactions']}** | **{_fmt_vnd(gt['total_sales'])}** | "
        f"**{_fmt_vnd(gt['total_purchase'])}** | **{_fmt_vnd(gt['total_expense'])}** | "
        f"**{_fmt_vnd(gt['total_customer_debt_collected'])}** | **{_fmt_vnd(gt['total_supplier_debt_paid'])}** | "
        f"**{_fmt_vnd(gt['final_receivable'])}** | **{_fmt_vnd(gt['final_payable'])}** |"
    )

    lines += [
        "",
        "### Tổng hợp phân bổ 7 Intent",
        "| Intent | Tổng 7 ngày | Trung bình / ngày |",
        "|---|---:|---:|",
    ]
    for intent_name, cnt in gt["intent_totals"].items():
        lines.append(f"| `{intent_name}` | **{cnt}** | {cnt / 7:.1f} |")

    lines += [
        "",
        "---",
        "",
        "## 3. CHI TIẾT 1.400 GIAO DỊCH THEO TỪNG NGÀY (NGÀY 1 → NGÀY 7)",
    ]

    for d in data["days"]:
        ec = d["expected_closing"]
        cs = d["closing_schedule"]
        lines += [
            "",
            f"### NGÀY {d['day']} — `{d['date']}` ({d['transaction_count']} giao dịch | Chốt sổ lúc `{cs['final_closing_time'][11:]}`)",
        ]
        if d["price_event"]:
            lines.append(f"> **Biến động giá:** {d['price_event']['title']}")
        if cs["reopen_and_reclose"] and cs["day6_before_reclose"]:
            b = cs["day6_before_reclose"]
            lines.append(
                f"> **Test Chốt lại sổ (Ngày 6):** Chốt lần 1 lúc `18:00:00` ({b['transaction_count_before_late']} GD, doanh thu {_fmt_vnd(b['total_sales_before_late'])}) "
                f"→ Phát sinh **2 giao dịch muộn** lúc `19:30` & `19:35` (`late_transaction_count = 2`, `needs_reclose = true`) "
                f"→ Mở lại (`OPEN`) & Chốt lại (`CLOSED`) lúc `20:00:00`."
            )
        if d["inventory_check_event"]:
            ic = d["inventory_check_event"]
            lines.append(
                f"> **Kiểm kho hao hụt (`{ic['reason']}`):** `{ic['product_name']}` lúc `{ic['timestamp'][11:]}` — "
                f"sổ sách `{ic['book_quantity']} kg` → thực tế `{ic['actual_quantity']} kg` ({ic['note']})."
            )

        stock_str = ", ".join(f"{k}: `{v:g}`" for k, v in d["ending_stock"].items())
        lines += [
            "",
            f"- **Tóm tắt chốt sổ Ngày {d['day']}:** Doanh thu **{_fmt_vnd(ec['total_sales'])}** | Nhập hàng **{_fmt_vnd(ec['total_purchase'])}** | Chi phí **{_fmt_vnd(ec['total_expense'])}** | Thu nợ KH **{_fmt_vnd(ec['customer_debt_collected'])}** | Trả nợ NCC **{_fmt_vnd(ec['supplier_debt_paid'])}** | Dư phải thu **{_fmt_vnd(ec['ending_receivable'])}** | Dư phải trả **{_fmt_vnd(ec['ending_payable'])}**",
            f"- **Tồn kho cuối Ngày {d['day']}:** {stock_str}",
            "- **Edge Cases bắt buộc phải FAIL (không ghi sổ):**",
        ]
        for edge in d["edge_cases"]:
            lines.append(f"  - `{edge['case_id']}`: *\"{edge['utterance_vi']}\"* → Kỳ vọng `{edge['expected_error_code']}` ({edge['reason']})")

        lines += [
            "",
            f"<details><summary>Xem đầy đủ {d['transaction_count']} giao dịch Ngày {d['day']} ({d['date']})</summary>",
            "",
            "| # | Mã GD | Giờ | Intent | TT | Đối tác | Câu nói (Voice / Text) | Tổng tiền | Đã trả | Công nợ +/- |",
            "|---:|---|---|---|---|---|---|---:|---:|---:|",
        ]
        for idx, tx in enumerate(d["transactions"], 1):
            hhmmss = tx["timestamp"][11:]
            cp = tx["counterparty_name"] or "—"
            debt_str = f"+{_fmt_vnd(tx['debt_delta'])}" if tx["debt_delta"] > 0 else (_fmt_vnd(tx["debt_delta"]) if tx["debt_delta"] < 0 else "0đ")
            late_tag = " `[MUỘN]`" if tx.get("is_late_after_first_closing") else ""
            utt = tx["utterance_vi"].replace("|", "/")
            lines.append(
                f"| {idx} | `{tx['tx_id']}` | `{hhmmss}`{late_tag} | `{tx['intent']}` | `{tx['payment_status']}` | "
                f"{cp} | {utt} | {_fmt_vnd(tx['total_amount'])} | {_fmt_vnd(tx['amount_paid'])} | {debt_str} |"
            )
        lines += [
            "",
            "</details>",
        ]

    md_path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate 7-day ~200 tx/day butcher shop dataset for V1.2")
    parser.add_argument("--tx-per-day", type=int, default=200, help="Số giao dịch mỗi ngày (mặc định: 200)")
    parser.add_argument("--seed", type=int, default=42, help="Random seed cố định để tái lập")
    parser.add_argument("--start-date", type=str, default="2026-11-23", help="Ngày bắt đầu (YYYY-MM-DD)")
    parser.add_argument("--out-dir", type=str, default="datasets/ba_ban_thit_7days_v1.2", help="Thư mục xuất dataset JSON/CSV")
    parser.add_argument("--md-out", type=str, default="tests/dataset_7_ngay_ba_ban_thit_v1.2.md", help="Đường dẫn file Markdown trong thư mục tests/")
    args = parser.parse_args()

    data = generate_dataset(tx_per_day=args.tx_per_day, seed=args.seed, start_date=args.start_date)
    out_dir = Path(args.out_dir)
    export_files(data, out_dir)
    md_path = Path(args.md_out)
    export_markdown(data, md_path)

    # Assert toàn vẹn dữ liệu
    for d in data["days"]:
        for pname, qty in d["ending_stock"].items():
            assert qty >= 0, f"Âm kho ngày {d['day']} sản phẩm {pname}: {qty}"

    gt = data["grand_totals"]
    print(f"Generated {gt['total_transactions']} transactions across {gt['total_days']} days -> {out_dir}")
    print(f"Exported Markdown -> {md_path} ({md_path.stat().st_size:,} bytes)")
    print(f"Intent totals: {gt['intent_totals']}")
    print(
        f"7-Day Totals | Sales: {gt['total_sales']:,}đ | Purchase: {gt['total_purchase']:,}đ | "
        f"Expense: {gt['total_expense']:,}đ | Final Receivable: {gt['final_receivable']:,}đ | "
        f"Final Payable: {gt['final_payable']:,}đ"
    )
    print("\nDaily Summary:")
    for d in data["days"]:
        ec = d["expected_closing"]
        print(
            f"  Day {d['day']} ({d['date']}, close {d['closing_schedule']['final_closing_time'][11:]}): "
            f"tx={d['transaction_count']} | sales={ec['total_sales']:,} | buy={ec['total_purchase']:,} | "
            f"exp={ec['total_expense']:,} | recv_end={ec['ending_receivable']:,} | pay_end={ec['ending_payable']:,}"
        )


if __name__ == "__main__":
    main()
