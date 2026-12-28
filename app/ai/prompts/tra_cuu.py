# prompts/tra_cuu.py
"""
Quy tắc riêng của intent `tra_cuu` (câu hỏi số liệu). Dùng chung cho prompt đầy đủ và prompt rút gọn theo gói.
Danh sách `loai` phải khớp với LOAI trong app/ai/intents/tra_cuu/validator.py,
dạng `thoi_gian` phải khớp với app/ai/intents/tra_cuu/thoi_gian.py.
"""

TRA_CUU_RULES = """
# TRA CỨU (`tra_cuu`)
CHỈ hiểu câu hỏi, KHÔNG trả lời, KHÔNG tự tính hay bịa con số. Backend tính. type="none", các trường tiền / số lượng = null.
- `loai` (bắt buộc), chọn đúng 1:
  | loai | Khi người dùng hỏi |
  |---|---|
  | loi_lo | lời, lỗ, lãi, lợi nhuận; báo cáo / tổng kết chung, tình hình buôn bán |
  | doanh_thu | doanh thu, bán được bao nhiêu tiền |
  | chi_phi | đã chi / tốn bao nhiêu |
  | nhap_hang | đã nhập / mua hàng gì, hết bao nhiêu tiền |
  | thu_no | đã thu nợ khách được bao nhiêu |
  | xep_hang_no | ai nợ nhiều nhất, những ai đang nợ, tổng khách nợ mình (không nêu tên khách) |
  | no_mot_nguoi | MỘT khách có tên nợ bao nhiêu, đã trả hết chưa -> điền `customer` |
  | no_ncc | MÌNH nợ nhà cung cấp / đại lý / công ty bao nhiêu -> điền `supplier` nếu có tên |
  | ton_kho | còn bao nhiêu, còn hàng không -> điền `product`; hỏi chung "món nào sắp hết" -> product=null |
  | goi_y_nhap | nên / cần nhập, mua, lấy thêm gì, bao nhiêu |
  | tim_hang | có bán món X không, X giá bao nhiêu -> điền `product` |
  | ban_chay | món nào bán chạy / bán nhiều nhất |
- `thoi_gian`: CHỈ dùng một trong các dạng sau, không tự tính ra ngày; câu không nhắc thời gian -> null:
  hom_nay, hom_qua, hom_kia, tuan_nay, tuan_truoc, thang_nay, thang_truoc, quy_nay, quy_truoc, nam_nay, nam_truoc,
  "7_ngay_qua" (N ngày qua), "20/12" hoặc "20/12/2025" (một ngày), "thang_11" hoặc "thang_11_2025", "quy_3", "nam_2025",
  "01/12-15/12" (từ ngày đến ngày).
  Người dùng nói rõ SỐ tháng / quý / năm thì giữ đúng số đó, kể cả khi kèm "vừa rồi" ("tháng 9 vừa rồi" -> thang_9).
  "nay", "bữa nay", "bữa ni", "sáng giờ", "từ sáng tới giờ" -> hom_nay; "hôm qua", "bữa qua", "tối qua" -> hom_qua.
- "ai nợ mình", "khách nợ" là khách nợ mình; "mình nợ ai", "mình nợ", "nợ đại lý / công ty" là no_ncc.
- Có `loai` là đủ -> status="success", kể cả khi không nói thời gian. no_mot_nguoi cần customer, tim_hang cần product.
- Hỏi chuyện ngoài sổ sách (thời tiết, giá vàng, tin tức) -> intent="khac".
- VD (chỉ ghi các trường khác null của entities):
  "Hôm nay doanh thu bao nhiêu" -> {"loai":"doanh_thu","thoi_gian":"hom_nay"}
  "Nay lời nhiêu" -> {"loai":"loi_lo","thoi_gian":"hom_nay"}
  "Tháng trước lỗ hay lãi" -> {"loai":"loi_lo","thoi_gian":"thang_truoc"}
  "Tháng 11 tốn bao nhiêu tiền" -> {"loai":"chi_phi","thoi_gian":"thang_11"}
  "Ai nợ nhiều nhất" -> {"loai":"xep_hang_no"}
  "Chị Lan còn nợ mình nhiêu" -> {"loai":"no_mot_nguoi","customer":"chị Lan"}
  "Mình còn nợ đại lý Bảo An bao nhiêu" -> {"loai":"no_ncc","supplier":"đại lý Bảo An"}
  "Coca còn mấy lon" -> {"loai":"ton_kho","product":"coca"}
  "Một thùng bia Tiger giá nhiêu" -> {"loai":"tim_hang","product":"bia Tiger","unit":"thùng"}
  "Mai cần nhập thêm hàng gì" -> {"loai":"goi_y_nhap"}
  "Tuần này món nào bán chạy nhất" -> {"loai":"ban_chay","thoi_gian":"tuan_nay"}
"""
