# Hướng dẫn chạy VoiceCashBook BE

Lệnh dưới đây viết cho Windows (Git Bash / PowerShell). Chạy từ thư mục gốc `BE`.

## 1. Yêu cầu

- Python 3.10+ (Docker dùng 3.11; nên dùng 3.11 trở lên vì Google đã bỏ hỗ trợ 3.10)
- MySQL 8 hoặc TiDB
- FFmpeg có trong `PATH` (xử lý audio)
- Redis (tùy chọn; không có thì session lưu ở bảng `User_Pending_Confirmation`)

## 2. Cài thư viện

```bash
python -m venv .venv
./.venv/Scripts/python.exe -m pip install -r requirements.txt
```

Để chạy test, cài thêm:

```bash
./.venv/Scripts/python.exe -m pip install -r requirements-dev.txt
```

## 3. Tạo file `.env`

Đặt ở thư mục gốc, không commit lên Git.

| Biến | Bắt buộc | Ghi chú |
| :--- | :---: | :--- |
| `MYSQL_TRACKER_URL` | ✅ | URL TiDB Cloud: `mysql+pymysql://user:pass@host:port/db`. Luôn phải khai báo, kể cả khi dùng MySQL trên máy |
| `DB_MODE` | | `tidb` (mặc định) hoặc `local`. Hai DB không tự đồng bộ |
| `MYSQL_LOCAL_URL` | khi `DB_MODE=local` | URL MySQL trên máy |
| `JWT_SECRET_KEY` | ✅ | Chuỗi bí mật bất kỳ |
| `GROQ_API_KEY` (`_2`, `_3`...) | ✅ | Cần cho STT và LLM, có thể khai nhiều key để xoay vòng |
| `ACTIVE_AI_MODEL` | | Mặc định `qwen_27b` (Qwen 27B trên Groq) |
| `GEMINI_API_KEY` | | Chỉ cần khi dùng STT Gemini |
| `APP_ENV` | | `development` khi chạy local |
| `ACCESS_TOKEN_EXPIRE_MINUTES`, `REFRESH_TOKEN_EXPIRE_DAYS` | | Thời hạn token |
| `REDIS_URL` | | Bỏ trống thì dùng DB làm session store |
| `GOOGLE_*_CLIENT_ID` | | Đăng nhập Google |
| `SMTP_*` | | Gửi OTP qua email |
| `CLOUDINARY_NAME`, `CLOUDINARY_API_KEY`, `CLOUDINARY_API_SECRET` | | Lưu file / audio |
| `WEB_DIST_DIR` | | Thư mục `dist` bản web của app mobile, BE phục vụ ở `/` |
| `DEBT_REMINDER_ENABLED` | | `false` để tắt nhắc công nợ tự động |
| `SYSTEM_LOG_FEATURES` | | Mức ghi system log theo chức năng, vd `report=ERROR,notification=WARNING` (xem dưới) |

**Bắt buộc có file `firebase-service-account.json` ở thư mục gốc**: BE đọc file này ngay khi khởi động, thiếu thì không chạy. Không commit file này lên Git.

**System log theo chức năng** (`app/configs/system_log_settings.py`): hiện chỉ ghi API mobile, API admin (`/api/v1/admin/...`) tạm thời không ghi.
Mỗi chức năng một mức: `ALL` (ghi mọi request), `WARNING` (chỉ lỗi 4xx / 5xx), `ERROR` (chỉ lỗi 5xx), `OFF` (không ghi). Mặc định mọi chức năng mobile là `ALL`, mọi chức năng admin là `OFF`.
Mã chức năng mobile: `auth`, `stt`, `agent`, `transaction`, `product`, `inventory`, `customer`, `supplier`, `debt`, `report`, `closing`, `notification`, `other`.
Mã chức năng admin (mặc định `OFF`): `admin_dashboard`, `admin_user`, `admin_product`, `admin_transaction`, `admin_voice`, `admin_dataset`, `admin_rbac`, `admin_system_log`, `admin` (các API admin còn lại).
Admin cũng chỉnh được trên trang System Logs > tab "Cài đặt ghi log".
Đổi mức bằng `SYSTEM_LOG_FEATURES` trong `.env` rồi khởi động lại server; cặp sai bị bỏ qua (có cảnh báo trong log).

## 4. Migration và dữ liệu phân quyền

```bash
./.venv/Scripts/python.exe scripts/run_migrations.py
./.venv/Scripts/python.exe scripts/seed_rbac.py   # chỉ khi cần seed lại role / permission
```

Chạy lại migration sau mỗi lần pull code mới có file trong `alembic/versions/`. Dùng DB thật thì cần hỏi trước khi chạy.

## 5. Chạy server

```bash
./.venv/Scripts/python.exe -m uvicorn app.main:app --reload
```

| Địa chỉ | Mô tả |
| :--- | :--- |
| http://127.0.0.1:8000/docs | Swagger UI |
| http://127.0.0.1:8000/redoc | ReDoc |
| http://127.0.0.1:8000/health | Health check |

Để điện thoại hoặc máy khác trong LAN gọi được, thêm `--host 0.0.0.0`.

## 6. Chạy test

Thư mục `tests/` không nằm trong Git (chỉ có trên máy dev).

```bash
PYTHONIOENCODING=utf-8 ./.venv/Scripts/python.exe -m pytest tests -q
PYTHONIOENCODING=utf-8 ./.venv/Scripts/python.exe -m pytest tests/<tên_file>.py -q   # một file
```

Test mặc định dùng SQLite trong bộ nhớ. 4 test tranh chấp tồn kho chỉ chạy khi có MySQL test riêng (tên database phải kết thúc bằng `_test`):

```bash
set TEST_MYSQL_URL=mysql+pymysql://user:pass@127.0.0.1:3306/voicecash_test
```

## 7. Chạy bằng Docker

Compose chạy 2 container: `api` (FastAPI, chỉ mở trong mạng nội bộ Docker) và `nginx` (nhận HTTPS ở cổng 443, chuyển HTTP cổng 80 sang HTTPS). Không gọi thẳng cổng 8000 từ ngoài được.

### Chuẩn bị

- Cài Docker Desktop (Windows) và bật nó lên. Kiểm tra: `docker --version`, `docker compose version`.
- Có file `.env` cùng thư mục với `docker-compose.yml` (xem mục 3).
- Có file `firebase-service-account.json` ở thư mục gốc. File được mount vào container, không đóng gói vào image. Thiếu file thì Docker tạo nhầm một thư mục cùng tên và BE không khởi động được.
- Có chứng chỉ `fullchain.pem` và `privkey.pem` trong `deploy/nginx/certs/`:
  - thử nghiệm: `sh deploy/nginx/gen-self-signed.sh localhost` (chạy trong Git Bash, cần `openssl`; trình duyệt sẽ cảnh báo chứng chỉ);
  - production: Let's Encrypt (certbot), chép 2 file vào thư mục trên.
- Cổng 80 và 443 trên máy đang trống.

### Biến riêng khi chạy Docker

Đặt trong `.env`:

| Biến | Mặc định | Ghi chú |
| :--- | :--- | :--- |
| `DB_MODE_DEPLOY` | `tidb` | Container **bỏ qua `DB_MODE`** để `.env` máy dev không làm nó nối vào `localhost` |
| `APP_ENV`, `ENVIRONMENT` | `production` | `.env` đang có `APP_ENV=development` thì container cũng dùng giá trị đó, nhớ đổi khi lên production |
| `CORS_ORIGINS` | `https://admin.example.com` | Phải đổi thành đúng domain trang Admin |
| `RATE_LIMIT_ENABLED` | `true` | Giới hạn tần suất ở BE; Nginx có giới hạn riêng |

Muốn container dùng MySQL trên máy: đặt `DB_MODE_DEPLOY=local` và trong `MYSQL_LOCAL_URL` dùng `host.docker.internal` thay cho `127.0.0.1` (trong container, `127.0.0.1` là chính container đó).

### Chạy

```bash
docker compose up -d --build     # build image và chạy nền
docker compose ps                # cột STATUS của api phải là "healthy"
docker compose logs -f api       # xem log (Ctrl+C để thoát, container vẫn chạy)
```

Khi khởi động, container tự chạy `python scripts/run_migrations.py` (qua `docker-entrypoint.sh`) rồi mở Uvicorn 4 worker. **Migration chạy trên DB đang chọn**, nên kiểm tra kỹ `DB_MODE_DEPLOY` trước. Nếu migration lỗi thì `api` không lên, xem nguyên nhân bằng `docker compose logs api`.

Kiểm tra (`-k` để chấp nhận chứng chỉ tự ký):

```bash
curl -k https://localhost/health
```

Swagger: https://localhost/docs.

### Lệnh hay dùng

| Việc | Lệnh |
| :--- | :--- |
| Dừng, giữ container | `docker compose stop` |
| Dừng và xoá container | `docker compose down` |
| Khởi động lại API | `docker compose restart api` |
| Nạp lại Nginx sau khi đổi chứng chỉ / cấu hình | `docker compose restart nginx` |
| Build lại sau khi sửa code hoặc `requirements.txt` | `docker compose up -d --build` |
| Build lại từ đầu, không dùng cache | `docker compose build --no-cache` |
| Vào shell trong container | `docker compose exec api sh` |
| Chạy migration thủ công | `docker compose exec api python scripts/run_migrations.py` |
| Seed lại role / permission | `docker compose exec api python scripts/seed_rbac.py` |

`docker compose down` không xoá dữ liệu: log (`app_logs`), Data Lake (`app_data_lake`) và cài đặt lúc chạy (`app_runtime`) nằm trong volume. Muốn xoá cả volume thì thêm `-v` (mất dữ liệu, cân nhắc trước).

### Đổi cấu hình

- Đổi `.env` thì chạy `docker compose up -d` để container nạp lại (không cần build).
- Đổi số worker: sửa `--workers` ở dòng `CMD` trong `Dockerfile` rồi build lại.
- Đổi cổng ngoài: sửa `ports` của `nginx` trong `docker-compose.yml`. Nginx chuyển HTTP về cổng HTTPS chuẩn, nên nếu đổi cổng 443 thì gọi thẳng bằng `https://...:<cổng>`.
- File ghi âm tải lên tối đa 25 MB (`client_max_body_size` trong `deploy/nginx/default.conf`).
- Redis: đặt `REDIS_URL` trong `.env`. Compose chưa có Redis, cần chạy riêng.

### Lưu ý

- `.dockerignore` đã loại `.env`, khóa Firebase, chứng chỉ, `tests/` và dữ liệu huấn luyện khỏi image, nên không chạy test trong container được.

## 8. Dùng ngrok

Để thử với điện thoại hoặc trang web cần HTTPS, chạy BE trực tiếp (mục 5) rồi mở ngrok vào cổng 8000:

```bash
ngrok http 8000
```

Nếu BE chạy bằng Docker thì trỏ vào Nginx:

```bash
ngrok http https://localhost:443
```

ngrok in ra một link `https://...`, dùng link đó (không kèm `/api/v1`) làm địa chỉ BE cho app mobile. Kiểm tra bằng cách mở `<link>/health`.

- Link đổi thì phải cập nhật lại ở app mobile và Admin.
- Trình duyệt gọi thẳng tới link này từ domain khác thì thêm domain đó vào `CORS_ORIGINS`. App trên điện thoại không bị CORS chặn.

## 9. Lỗi thường gặp

| Hiện tượng | Cách xử lý |
| :--- | :--- |
| `No module named 'redis'` trong log | Chỉ là thông báo; app dùng DB làm session store. Cài lại `requirements.txt` và đặt `REDIS_URL` nếu muốn dùng Redis. |
| STT báo lỗi ffmpeg | Cài FFmpeg và thêm vào `PATH`. |
| Lỗi kết nối DB | Xem `DB_MODE` đang chọn bên nào rồi kiểm tra URL tương ứng (`MYSQL_LOCAL_URL` hoặc `MYSQL_TRACKER_URL`); TiDB cần SSL. |
| Không thấy `firebase-service-account.json` khi khởi động | Đặt file ở thư mục gốc (xem mục 3). |
| Container `nginx` thoát ngay | Thiếu chứng chỉ trong `deploy/nginx/certs/`, hoặc cổng 80 / 443 đang bị chiếm. |
| `429 Too Many Requests` | Vượt giới hạn tần suất, chờ hết thời gian trong header `Retry-After`. |
