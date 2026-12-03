# VoiceCashBook Data Lake Architecture

Thư mục lưu trữ dữ liệu nghiên cứu và huấn luyện AI cho hệ thống VoiceCashBook.
Data Lake **không thay thế MySQL**: MySQL lưu giao dịch chính thức, Data Lake lưu dữ liệu phục vụ đánh giá và cải tiến AI.

## 3 vùng (tầng) dữ liệu

| Vùng | Thư mục | Nội dung |
|---|---|---|
| 1. **Raw** (Bronze) | `raw/voice/` | Tham chiếu metadata âm thanh và transcript thô khi người dùng ghi âm. |
| 2. **Processed** (Silver) | `processed/ai_result/` | Snapshot kết quả phân tích AI (transcript, văn bản chuẩn hóa, intent, entities) theo từng bản ghi. Kèm số token LLM: `input_tokens`, `output_tokens`, `token_usage` (`total_tokens`, `llm_calls`, `calls[]` — model, token, độ trễ từng lần gọi; nhiều lần gọi trong một giao dịch được cộng dồn). |
| | `processed/correction/` | Hiệu chỉnh của người dùng so với kết quả AI (Human-in-the-loop): bản AI hiểu, bản người dùng sửa, phần khác biệt. |
| 3. **Dataset** (sơ khai, chưa đạt Gold) | `dataset/` | Mẫu hoàn chỉnh (giao dịch đã được xác nhận), đã đối chiếu hiệu chỉnh, phục vụ AI Evaluation & Research (WER, Intent Accuracy, Entity F1). Cũng có `input_tokens`, `output_tokens`, `token_usage`. |

> Trước đây hiệu chỉnh nằm ở vùng riêng `feedback/correction/`. Từ 2026-12-01 đã gộp vào vùng Processed (`processed/correction/`); backend vẫn đọc dự phòng đường dẫn cũ nếu còn file.

> **Lưu ý**: Các tệp JSON chi tiết sinh ra trong quá trình chạy ứng dụng (`YYYY-MM-DD/*.json`) được quản lý cục bộ và bỏ qua bởi Git (thông qua `.gitignore`) để tránh làm phình repository và bảo mật thông tin giao dịch người dùng.
