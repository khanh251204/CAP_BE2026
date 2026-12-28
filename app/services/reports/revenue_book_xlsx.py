"""Xuất sổ doanh thu ra Excel, bố cục theo mẫu S1a-HKD."""
from datetime import date
from io import BytesIO
from typing import Any, Dict

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, Side

FONT = "Times New Roman"
THIN = Side(style="thin")
BOX = Border(left=THIN, right=THIN, top=THIN, bottom=THIN)


def build_xlsx(book: Dict[str, Any], owner: Dict[str, str]) -> bytes:
    wb = Workbook()
    ws = wb.active
    ws.title = "S1a-HKD"
    for col, width in zip("ABC", (16, 56, 24)):
        ws.column_dimensions[col].width = width

    def put(cell: str, value, bold=False, italic=False, align="left", box=False, size=12):
        c = ws[cell]
        c.value = value
        if isinstance(value, str):
            c.data_type = "s"  # tên hàng, tên quán bắt đầu bằng "=" vẫn là chữ, không thành công thức
        c.font = Font(name=FONT, size=size, bold=bold, italic=italic)
        c.alignment = Alignment(horizontal=align, vertical="center", wrap_text=True)
        if box:
            c.border = BOX
        return c

    form = book["form"]
    ws.merge_cells("A1:B1"), ws.merge_cells("A2:B2"), ws.merge_cells("A3:B3")
    put("A1", f"HỘ, CÁ NHÂN KINH DOANH: {owner['name']}", bold=True)
    put("A2", f"Địa chỉ: {owner['address']}")
    put("A3", f"Mã số thuế: {owner['tax_code']}")
    put("C1", f"Mẫu số {form['code']}", bold=True, align="center")
    ws.merge_cells("C2:C3")
    put("C2", f"({form['basis']})", italic=True, align="center", size=9)
    ws.row_dimensions[2].height = ws.row_dimensions[3].height = 30

    for row, text, style in (
        (5, form["title"], {"bold": True, "size": 14}),
        (6, f"Địa điểm kinh doanh: {owner['place']}", {}),
        (7, f"Kỳ kê khai: {book['period']['label']}", {}),
        (8, "Đơn vị tính: đồng", {"italic": True}),
    ):
        ws.merge_cells(f"A{row}:C{row}")
        put(f"A{row}", text, align="right" if row == 8 else "center", **style)

    for col, head, code in (("A", "Ngày tháng", "A"), ("B", "Diễn giải", "B"), ("C", "Số tiền", "1")):
        put(f"{col}9", head, bold=True, align="center", box=True)
        put(f"{col}10", code, align="center", box=True)

    r = 11
    for item in book["rows"]:
        put(f"A{r}", date.fromisoformat(item["date"]), align="center", box=True).number_format = "dd/mm/yyyy"
        put(f"B{r}", item["description"], box=True)
        put(f"C{r}", item["amount"], align="right", box=True).number_format = "#,##0"
        r += 1
    put(f"A{r}", None, box=True)
    put(f"B{r}", "Tổng cộng", bold=True, align="center", box=True)
    put(f"C{r}", f"=SUM(C11:C{r - 1})" if book["rows"] else 0, bold=True, align="right", box=True)
    if book["rows"]:
        ws[f"C{r}"].data_type = "f"
    ws[f"C{r}"].number_format = "#,##0"

    for offset, text, style in (
        (2, "Ngày ... tháng ... năm ...", {"italic": True}),
        (3, form["signer_title"], {"bold": True}),
        (4, "(Ký, ghi rõ họ tên, đóng dấu (nếu có))", {"italic": True}),
    ):
        ws.merge_cells(f"B{r + offset}:C{r + offset}")
        put(f"B{r + offset}", text, align="center", **style)

    ws.print_title_rows = "9:10"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth, ws.page_setup.fitToHeight = 1, 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    out = BytesIO()
    wb.save(out)
    return out.getvalue()
