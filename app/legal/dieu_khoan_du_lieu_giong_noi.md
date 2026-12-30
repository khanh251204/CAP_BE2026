# Điều khoản thu thập và sử dụng dữ liệu giọng nói

Bản nháp cho VoiceCash v2. Chưa được luật sư duyệt. Chỗ trong ngoặc vuông [ ] phải điền trước khi đăng.

## Tóm tắt

- Khi bạn bấm ghi âm, VoiceCash dùng giọng nói để ghi sổ cho bạn.
- Bản ghi âm và câu chữ được lưu lại, trên cả điện thoại và web.
- Dùng giọng nói để huấn luyện AI là lựa chọn riêng, mặc định tắt. Bạn không bật thì vẫn ghi sổ bằng giọng nói bình thường.
- Bạn có thể đổi ý, xin bản sao hoặc yêu cầu xóa bất cứ lúc nào.

## 1. Bên chịu trách nhiệm

[Tên cá nhân hoặc công ty], địa chỉ [địa chỉ], là bên quyết định mục đích và cách xử lý dữ liệu giọng nói. Liên hệ về dữ liệu cá nhân: [email], [số điện thoại].

## 2. Dữ liệu được thu

- Bản ghi âm từ lúc bạn bấm ghi đến lúc dừng. VoiceCash không ghi âm khi bạn chưa bấm.
- Câu chữ nhận ra từ bản ghi âm, và câu bạn đã sửa.
- Nội dung tách ra từ câu nói: loại giao dịch, tên hàng, số lượng, số tiền, tên khách hoặc nhà cung cấp.
- Thông tin đi kèm: tài khoản, thời điểm ghi, thời gian xử lý, kết quả thành công hay lỗi.

VoiceCash không dùng giọng nói để nhận dạng bạn là ai và không tạo mẫu giọng của bạn. Nếu sau này có chức năng đó, VoiceCash sẽ xin đồng ý riêng.

## 3. Mục đích, và lựa chọn của bạn

**Mục đích A: ghi sổ bằng giọng nói.** Chuyển giọng nói thành chữ, tách giao dịch để bạn kiểm tra và xác nhận, lưu lại để tra cứu và sửa lỗi nhận dạng. Cần đồng ý mục này để dùng ghi âm. Không đồng ý thì bạn vẫn ghi sổ được bằng Chọn nhanh.

**Mục đích B: huấn luyện và đánh giá AI (không bắt buộc).** Dùng bản ghi âm, câu chữ và phần bạn đã sửa để cải thiện khả năng nhận giọng nói và hiểu câu của VoiceCash. Từ chối mục này không ảnh hưởng tới chức năng, giá gói hay số câu được dùng.

Hai mục được hỏi riêng. Không chọn hoặc bỏ qua được hiểu là không đồng ý. VoiceCash không bán dữ liệu giọng nói và không dùng để quảng cáo.

## 4. Dữ liệu được xử lý ở đâu

| Bước | Nơi xử lý | Dữ liệu |
|---|---|---|
| Chuyển giọng nói thành chữ | Máy chủ VoiceCash; khi mô hình trên máy chủ không dùng được thì gửi tới Groq (Mỹ) | Bản ghi âm |
| Tách giao dịch từ câu chữ | Groq (Mỹ) | Câu chữ |
| Lưu bản ghi âm | Cloudinary | Bản ghi âm |
| Lưu câu chữ và giao dịch | TiDB Cloud, vùng Singapore | Câu chữ, giao dịch |

Các dịch vụ trên có thể đặt máy chủ ngoài Việt Nam, nên dữ liệu của bạn có thể được chuyển ra nước ngoài. Khi đổi hoặc thêm bên nhận dữ liệu, VoiceCash cập nhật điều khoản này và hỏi lại bạn.

## 5. Ai được nghe và xem

Người quản trị VoiceCash được phân quyền có thể nghe bản ghi âm và xem câu chữ để sửa lỗi nhận dạng. Nếu bạn đồng ý mục đích B, người được phân quyền có thể nghe để gán nhãn dữ liệu. Cửa hàng khác không nghe được bản ghi của bạn. Nhân viên trong cửa hàng được hỏi đồng ý riêng trên tài khoản của chính họ; chủ cửa hàng không đồng ý thay.

## 6. Thời gian lưu

- Bản ghi âm: tối đa [12] tháng kể từ ngày ghi, hoặc tới khi bạn yêu cầu xóa, tùy điều kiện nào đến trước.
- Câu chữ gắn với giao dịch: lưu cùng sổ sách của bạn, tới khi bạn xóa tài khoản.
- Dữ liệu đã đưa vào tập huấn luyện: được gỡ khỏi các lần huấn luyện sau khi bạn rút đồng ý. Mô hình đã huấn luyện xong trước đó không thể tách riêng phần của bạn ra.

## 7. Quyền của bạn

- Biết, xem và xin bản sao dữ liệu giọng nói của mình.
- Sửa câu chữ bị nhận sai.
- Rút đồng ý từng mục đích trong Cài đặt, mục Quyền riêng tư. Việc rút không làm mất hiệu lực của phần đã xử lý trước đó.
- Yêu cầu xóa, hạn chế hoặc phản đối việc xử lý.
- Khiếu nại với VoiceCash hoặc cơ quan có thẩm quyền.

Gửi yêu cầu tới [email]. VoiceCash phản hồi trong 2 ngày làm việc và hoàn tất việc xóa trong 20 ngày, hoặc 30 ngày nếu cần bên cung cấp dịch vụ cùng thực hiện. Trường hợp cần gia hạn, VoiceCash báo lý do cho bạn.

## 8. Giọng nói và thông tin của người khác

Bản ghi âm có thể lẫn giọng hoặc tên của khách hàng, người bán, người trong nhà. Bạn nên báo cho người đang có mặt trước khi ghi, chỉ nói phần cần để ghi sổ, và không đọc mật khẩu, mã OTP, số thẻ hoặc số giấy tờ tùy thân.

Người dưới 16 tuổi chỉ dùng chức năng ghi âm khi có người đại diện theo pháp luật đồng ý.

## 9. Bảo vệ dữ liệu và sự cố

Dữ liệu được truyền qua kết nối mã hóa và chỉ người được phân quyền mới xem được. Khi xảy ra sự cố có thể gây hại cho bạn, VoiceCash báo cơ quan có thẩm quyền theo thời hạn luật định và thông báo cho bạn qua ứng dụng hoặc email.

## 10. Kết quả AI

AI có thể nghe nhầm tên hàng, số lượng hoặc số tiền. Giao dịch chỉ được ghi vào sổ sau khi bạn kiểm tra và xác nhận.

## 11. Thay đổi điều khoản

Mỗi bản có số hiệu và ngày hiệu lực. Khi thay đổi mục đích, loại dữ liệu hoặc bên nhận dữ liệu, VoiceCash hỏi lại sự đồng ý của bạn. Bạn xem lại được bản mình đã đồng ý.
