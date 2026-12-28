"""
Đọc và kiểm tra file XML hóa đơn điện tử (cấu trúc HDon / DLHDon / NDHDon / DSCKS).

Chỉ cảnh báo điều nhìn thấy trong file: nội dung bị sửa sau khi ký, tính sai, thiếu thông tin.
Không kết luận hóa đơn thật hay giả: trạng thái (hủy, thay thế, không tồn tại) phải tra trên cổng cơ quan thuế.
Tính toán do code làm, không dùng AI, không gửi file ra ngoài.
"""
import re
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional

from lxml import etree

from app.services.invoice import xml_signature

MAX_BYTES = 3 * 1024 * 1024
SERIOUS, REVIEW, OK, INFO = "serious", "review", "ok", "info"
_MONEY = Decimal("1")          # lệch 1 đồng do làm tròn
_ADJUST = {"1": "thay thế", "2": "điều chỉnh"}


class InvalidInvoiceError(ValueError):
    """File không phải hóa đơn XML đọc được; nội dung lỗi hiện thẳng cho người dùng."""


def _local(node) -> str:
    return etree.QName(node).localname


def _child(node, *path):
    """Đi theo tên thẻ, bỏ qua namespace (mỗi nhà cung cấp khai báo một kiểu)."""
    for name in path:
        if node is None:
            return None
        node = next((c for c in node.iterchildren(etree.Element) if _local(c) == name), None)
    return node


def _text(node, *path) -> Optional[str]:
    found = _child(node, *path)
    value = " ".join("".join(found.itertext()).split()) if found is not None else ""
    return value or None


def _num(node, *path) -> Optional[Decimal]:
    raw = _text(node, *path)
    if raw is None:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    return value if value.is_finite() else None


def _day(raw: Optional[str]) -> Optional[date]:
    try:
        return datetime.strptime((raw or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return None


def valid_tax_code(code: Optional[str]) -> Optional[bool]:
    """True / False; None khi là số định danh cá nhân 12 số (không có số kiểm tra để đối chiếu)."""
    code = (code or "").replace(" ", "")
    if re.fullmatch(r"[0-9]{12}", code):
        return None
    if not re.fullmatch(r"[0-9]{10}(-?[0-9]{3})?", code):
        return False
    total = sum(int(d) * w for d, w in zip(code, (31, 29, 23, 19, 17, 13, 7, 5, 3)))
    return 10 - total % 11 == int(code[9])


def parse_xml(data: bytes):
    if len(data) > MAX_BYTES:
        raise InvalidInvoiceError("File quá lớn. Hóa đơn XML thường chỉ vài trăm KB.")
    if data[:2] == b"PK":
        raise InvalidInvoiceError("Đây là file nén. Bạn giải nén rồi chọn file có đuôi .xml nhé.")
    if data[:4] == b"%PDF":
        raise InvalidInvoiceError("Đây là file PDF. Bạn chọn file có đuôi .xml, thường gửi kèm bản PDF.")
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    try:
        root = etree.fromstring(data, parser)
    except (etree.XMLSyntaxError, ValueError):
        raise InvalidInvoiceError("Không đọc được file này. Bạn chọn đúng file hóa đơn có đuôi .xml nhé.")
    # Hóa đơn không bao giờ có DOCTYPE; chặn hẳn để tránh file cài bẫy
    if root.getroottree().docinfo.doctype:
        raise InvalidInvoiceError("File có cấu trúc lạ, không phải hóa đơn điện tử.")
    invoices = [e for e in root.iter(etree.Element) if _local(e) == "HDon" and _child(e, "DLHDon") is not None]
    if not invoices:
        raise InvalidInvoiceError("File này không phải hóa đơn điện tử theo mẫu của cơ quan thuế.")
    if len(invoices) > 1:
        raise InvalidInvoiceError("File có nhiều hóa đơn. Bạn kiểm tra từng file một nhé.")
    return root, invoices[0]


def _read(invoice) -> Dict[str, Any]:
    data = _child(invoice, "DLHDon")
    head, body = _child(data, "TTChung"), _child(data, "NDHDon")
    pay = _child(body, "TToan")
    items = []
    for row in _child(body, "DSHHDVu") if _child(body, "DSHHDVu") is not None else []:
        if not isinstance(row.tag, str) or _local(row) != "HHDVu":
            continue
        items.append({
            "kind": _text(row, "TChat") or "1", "name": _text(row, "THHDVu"), "unit": _text(row, "DVTinh"),
            "quantity": _num(row, "SLuong"), "price": _num(row, "DGia"),
            "discount": _num(row, "STCKhau"), "amount": _num(row, "ThTien"),
        })
    fees = [_num(f, "TPhi") or Decimal(0) for f in (_child(pay, "DSLPhi") if _child(pay, "DSLPhi") is not None else [])
            if isinstance(f.tag, str)]
    return {
        "title": _text(head, "THDon"), "form_no": _text(head, "KHMSHDon"), "symbol": _text(head, "KHHDon"),
        "invoice_no": _text(head, "SHDon"), "date": _day(_text(head, "NLap")), "currency": _text(head, "DVTTe") or "VND",
        "tax_authority_code": _text(invoice, "MCCQT"),
        "seller": {"name": _text(body, "NBan", "Ten"), "tax_code": _text(body, "NBan", "MST"), "address": _text(body, "NBan", "DChi")},
        "buyer": {"name": _text(body, "NMua", "Ten") or _text(body, "NMua", "HVTNMHang"), "tax_code": _text(body, "NMua", "MST")},
        "related": {"kind": _text(head, "TTHDLQuan", "TCHDon"), "symbol": _text(head, "TTHDLQuan", "KHHDCLQuan"),
                    "no": _text(head, "TTHDLQuan", "SHDCLQuan")},
        "items": items, "before_tax": _num(pay, "TgTCThue"), "tax": _num(pay, "TgTThue"),
        "trade_discount": _num(pay, "TTCKTMai"), "fees": sum(fees, Decimal(0)), "total": _num(pay, "TgTTTBSo"),
    }


def _finding(level: str, code: str, title: str, detail: str) -> Dict[str, str]:
    return {"level": level, "code": code, "title": title, "detail": detail}


def money(value: Decimal) -> str:
    text = f"{value:,.2f}".rstrip("0").rstrip(".")
    return text.replace(",", "_").replace(".", ",").replace("_", ".")


def _check_header(inv: Dict[str, Any], today: date) -> List[Dict[str, str]]:
    out = []
    missing = [label for label, value in (
        ("tên người bán", inv["seller"]["name"]), ("mã số thuế người bán", inv["seller"]["tax_code"]),
        ("ký hiệu hóa đơn", inv["symbol"]), ("số hóa đơn", inv["invoice_no"]),
        ("ngày lập", inv["date"]), ("tổng tiền", inv["total"]),
    ) if value is None]
    if missing:
        out.append(_finding(REVIEW, "missing_fields", "Thiếu thông tin", f"Hóa đơn không có: {', '.join(missing)}."))
    code = inv["seller"]["tax_code"]
    if code and valid_tax_code(code) is False:
        out.append(_finding(REVIEW, "seller_tax_code", "Mã số thuế người bán không đúng dạng",
                            f"Mã {code} không khớp cách đánh số của cơ quan thuế. Bạn hỏi lại người bán."))
    if inv["date"] and inv["date"] > today:
        out.append(_finding(REVIEW, "future_date", "Ngày lập ở tương lai", f"Hóa đơn ghi ngày {inv['date']:%d/%m/%Y}."))
    symbol = (inv["symbol"] or "").upper()
    if symbol and not re.fullmatch(r"[CK][0-9]{2}[A-Z][A-Z0-9]{2}", symbol):
        out.append(_finding(REVIEW, "symbol", "Ký hiệu hóa đơn lạ", f"Ký hiệu {inv['symbol']} không đúng dạng thường gặp, ví dụ C26TAA."))
    elif symbol:
        if inv["date"] and int(symbol[1:3]) != inv["date"].year % 100:
            out.append(_finding(REVIEW, "symbol_year", "Năm trong ký hiệu không khớp ngày lập",
                                f"Ký hiệu {inv['symbol']} là của năm 20{symbol[1:3]}, hóa đơn lập năm {inv['date'].year}."))
        if symbol[0] == "C" and not inv["tax_authority_code"]:
            out.append(_finding(REVIEW, "missing_authority_code", "Thiếu mã của cơ quan thuế",
                                "Ký hiệu bắt đầu bằng chữ C là loại phải có mã, nhưng file không có. Có thể đây là bản nháp."))
    if inv["related"]["kind"] in _ADJUST:
        old = " ".join(x for x in (inv["related"]["symbol"], inv["related"]["no"]) if x)
        out.append(_finding(INFO, "related", f"Đây là hóa đơn {_ADJUST[inv['related']['kind']]}",
                            f"Liên quan hóa đơn cũ {old or 'không ghi số'}. Đừng ghi sổ cả hai."))
    return out


def _check_math(inv: Dict[str, Any]) -> List[Dict[str, str]]:
    out, wrong = [], []
    goods = Decimal(0)
    complete = bool(inv["items"])
    for i, it in enumerate(inv["items"], 1):
        if it["kind"] == "4":                 # dòng ghi chú
            continue
        amount = it["amount"]
        if amount is None:
            complete = complete and it["kind"] == "2"   # hàng khuyến mại có thể không ghi tiền
            continue
        if it["kind"] == "3":                 # chiết khấu thương mại: trừ đi, file có thể ghi số dương hoặc âm
            goods -= abs(amount)
            continue
        goods += amount
        if it["quantity"] is not None and it["price"] is not None and it["kind"] == "1":
            gross = it["quantity"] * it["price"]
            # Có nơi ghi thành tiền trước chiết khấu, có nơi ghi sau
            if min(abs(gross - amount), abs(gross - (it["discount"] or 0) - amount)) > _MONEY:
                wrong.append(f"dòng {i} ({it['name'] or 'không tên'}): {money(it['quantity'])} x {money(it['price'])} "
                             f"= {money(gross)}, hóa đơn ghi {money(amount)}")
    if wrong:
        more = f" và {len(wrong) - 3} dòng khác" if len(wrong) > 3 else ""
        out.append(_finding(REVIEW, "line_amount", "Có dòng hàng tính không khớp", "; ".join(wrong[:3]) + more + "."))

    slack = _MONEY * max(1, len(inv["items"]))  # mỗi dòng làm tròn riêng
    before, tax, total = inv["before_tax"], inv["tax"], inv["total"]
    discount = inv["trade_discount"] or Decimal(0)
    if complete and before is not None and min(abs(goods - before), abs(goods - discount - before)) > slack:
        out.append(_finding(REVIEW, "goods_total", "Cộng các dòng hàng không ra tiền hàng",
                            f"Cộng lại được {money(goods)}, hóa đơn ghi {money(before)}."))
    base = before if before is not None else (goods if complete else None)
    if base is not None and total is not None:
        expected = base + (tax or 0) + inv["fees"]
        if min(abs(expected - total), abs(expected - discount - total)) > slack:
            out.append(_finding(REVIEW, "grand_total", "Tổng thanh toán không khớp",
                                f"Tiền hàng cộng thuế được {money(expected)}, hóa đơn ghi {money(total)}."))
    return out


def _seller_signature(invoice):
    box = _child(invoice, "DSCKS", "NBan")
    found = [e for e in (box.iter(etree.Element) if box is not None else []) if e.tag == f"{xml_signature.DS}Signature"]
    return found[0] if found else None


def _check_signature(root, invoice, inv: Dict[str, Any]) -> List[Dict[str, str]]:
    signature = _seller_signature(invoice)
    if signature is None:
        if len(inv["symbol"] or "") > 3 and inv["symbol"][3].upper() == "M":
            return [_finding(INFO, "no_signature_pos", "Không có chữ ký số của người bán",
                             "Đây là hóa đơn từ máy tính tiền, loại này không bắt buộc có chữ ký số.")]
        return [_finding(REVIEW, "no_signature", "Không có chữ ký số của người bán",
                         "Có thể là bản nháp hoặc bản tải thiếu. Bạn xin người bán gửi lại file XML gốc.")]
    res = xml_signature.verify(root, signature, _child(invoice, "DLHDon"))
    if res["status"] == "tampered":
        return [_finding(SERIOUS, "tampered", "Nội dung không khớp chữ ký số",
                         "File đã bị thay đổi sau khi người bán ký, hoặc bị hỏng khi gửi. Đừng dùng file này, hãy xin lại bản gốc.")]
    if res["status"] == "not_covering":
        return [_finding(SERIOUS, "not_covering", "Chữ ký số không ký lên nội dung hóa đơn",
                         "Phần tiền và hàng có thể bị sửa mà chữ ký vẫn đúng. Hãy xin lại bản gốc.")]
    if res["status"] == "unsupported":
        return [_finding(REVIEW, "signature_unknown", "Chưa kiểm được chữ ký số",
                         "File dùng kiểu ký mà ứng dụng chưa hỗ trợ. Điều này không có nghĩa là hóa đơn sai.")]
    out = [_finding(OK, "signature_ok", "Nội dung còn nguyên từ lúc ký",
                    f"Người ký: {res['signer'] or 'không ghi tên'}. Ứng dụng chưa xác minh nơi cấp chữ ký số.")]
    seller = (inv["seller"]["tax_code"] or "").replace("-", "")
    signer = (res["tax_code"] or "").replace("-", "")
    if signer and seller and signer[:10] != seller[:10]:
        out.append(_finding(REVIEW, "signer_mismatch", "Người ký khác người bán",
                            f"Chữ ký số của mã số thuế {res['tax_code']}, người bán là {inv['seller']['tax_code']}."))
    if inv["date"] and not (res["not_before"].date() <= inv["date"] <= res["not_after"].date()):
        out.append(_finding(REVIEW, "certificate_expired", "Chữ ký số hết hạn hoặc chưa có hiệu lực",
                            f"Dùng được từ {res['not_before']:%d/%m/%Y} đến {res['not_after']:%d/%m/%Y}."))
    return out


def overall(findings: List[Dict[str, str]]) -> str:
    levels = {f["level"] for f in findings}
    return SERIOUS if SERIOUS in levels else REVIEW if REVIEW in levels else OK


def check(data: bytes, today: Optional[date] = None) -> Dict[str, Any]:
    root, invoice = parse_xml(data)
    inv = _read(invoice)
    findings = _check_signature(root, invoice, inv) + _check_header(inv, today or date.today())
    math = _check_math(inv)
    if not math and inv["total"] is not None and inv["items"]:
        math = [_finding(OK, "math_ok", "Các phép tính khớp", f"Tổng thanh toán {money(inv['total'])} {'đ' if inv['currency'] == 'VND' else inv['currency']}.")]
    return {"invoice": inv, "findings": findings + math}
