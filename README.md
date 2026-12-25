# 🎙️ VoiceCashBook – Backend

Backend của **VoiceCashBook** – sổ thu chi bằng giọng nói cho hộ kinh doanh nhỏ. Xây dựng bằng **FastAPI + SQLAlchemy + MySQL/TiDB**, cung cấp REST API và WebSocket cho ứng dụng React Native và trang Admin.

Người dùng chỉ cần nói *"bán 5 lon coca cho chị Lan, nợ 50k"* → hệ thống nhận dạng giọng nói, hiểu nghiệp vụ, kiểm tra tồn kho/công nợ, tạo **bản nháp** cho người dùng xác nhận, rồi mới ghi vào sổ.

> Tài liệu liên quan: [RUN.md](RUN.md) (hướng dẫn chạy chi tiết), [STATUS.md](STATUS.md) (tiến độ).

---

## 📑 Mục lục

1. [Công nghệ sử dụng](#-công-nghệ-sử-dụng)
2. [Kiến trúc tổng quan](#-kiến-trúc-tổng-quan)
3. [Kiến trúc phân lớp (Layered Architecture)](#-kiến-trúc-phân-lớp)
4. [Hệ thống AI Agent](#-hệ-thống-ai-agent)
5. [Cấu trúc thư mục](#-cấu-trúc-thư-mục)
6. [Cơ sở dữ liệu](#-cơ-sở-dữ-liệu)
7. [Bảo mật & phân quyền](#-bảo-mật--phân-quyền)
8. [Tác vụ nền & Realtime](#-tác-vụ-nền--realtime)
9. [Nhóm API chính](#-nhóm-api-chính)
10. [Cài đặt & chạy](#-cài-đặt--chạy)
11. [Kiểm thử](#-kiểm-thử)
12. [Quy ước phát triển](#-quy-ước-phát-triển)

---

## 🚀 Công nghệ sử dụng

| Nhóm | Công nghệ |
| :--- | :--- |
| Web framework | FastAPI, Uvicorn (multi-worker), Starlette WebSocket |
| ORM & Migration | SQLAlchemy 2.x, Alembic |
| Database | MySQL 8 trên máy hoặc TiDB Cloud (SSL), chọn bằng `DB_MODE` |
| Cache / Session | Redis (tùy chọn) – fallback bảng `User_Pending_Confirmation` |
| Speech-to-Text | Groq Whisper `whisper-large-v3-turbo` (mặc định) hoặc Gemini, FFmpeg + WebRTC VAD |
| LLM | `qwen/qwen3.8-27b` trên Groq (mặc định, đổi bằng `ACTIVE_AI_MODEL`), xoay vòng nhiều key Groq |
| Tool calling | MCP (FastMCP) – Product / Inventory / Debt / Expense |
| Xác thực | JWT (python-jose), bcrypt/passlib, Google OAuth, OTP qua email |
| Lưu trữ & Thông báo | Cloudinary (file/audio), Firebase Cloud Messaging (push), SMTP |
| Validation & Config | Pydantic v2, pydantic-settings |
| Triển khai | Docker (Python 3.11-slim, non-root), docker-compose + Nginx (HTTPS) |

---

## 🏗️ Kiến trúc tổng quan

```text
┌───────────────────────┐      ┌───────────────────────┐
│  Mobile (React Native)│      │   Admin Web Dashboard │
└───────────┬───────────┘      └───────────┬───────────┘
            │   REST /api/v1  ·  WebSocket /ws/*       │
            └──────────────────┬───────────────────────┘
                               ▼
┌──────────────────────────────────────────────────────────────┐
│                     FastAPI Application                      │
│  Middleware: SystemLog · SecurityHeaders · CORS · RateLimit  │
│  Guard: JWT + RBAC (require_permission) · Closing guard      │
├──────────────────────────────────────────────────────────────┤
│  Routes ─► Controllers ─► Services ─► Repositories ─► Models │
│                              │                               │
│                              ▼                               │
│                 AI Agent (app/ai) ─► MCP Tools               │
├──────────────────────────────────────────────────────────────┤
│  Background schedulers: Closing · Token/Notification cleanup │
│                         · Inactivity / Debt reminder (FCM)   │
└───────┬──────────────┬──────────────┬───────────────┬────────┘
        ▼              ▼              ▼               ▼
   MySQL / TiDB      Redis       Groq / Gemini   Cloudinary · FCM · SMTP
                   (tùy chọn)       APIs          · Data Lake (file)
```

Điểm khởi động là [app/main.py](app/main.py): khi `lifespan` chạy, ứng dụng sẽ
1. kiểm tra kết nối DB (`SELECT 1`),
2. cài **closing guard** – chặn ghi giao dịch vào kỳ đã chốt sổ,
3. đồng bộ danh mục quyền RBAC từ [app/configs/permissions.py](app/configs/permissions.py) vào DB,
4. khởi tạo Data Lake và các scheduler nền.

Mọi router được gắn dưới tiền tố `/api/v1`. Endpoint `/health` dùng cho Docker healthcheck. Đặt `WEB_DIST_DIR` thì `/` trả luôn bản web của app mobile (cùng địa chỉ với API).

---

## 🧱 Kiến trúc phân lớp

```text
HTTP Request
    │
    ▼
routes/        Khai báo endpoint, Depends (auth, permission), parse schema
    │
    ▼
controllers/   Điều phối request → service, định dạng response (không chứa nghiệp vụ)
    │
    ▼
services/      Business logic: bán hàng, công nợ FIFO, tồn kho, chốt sổ, báo cáo...
    │
    ▼
repositories/  Truy vấn DB (CRUD, query phân trang), luôn lọc theo user_id
    │
    ▼
models/        SQLAlchemy ORM (map 1-1 với bảng theo ERD)
```

| Lớp | Vai trò | Ví dụ |
| :--- | :--- | :--- |
| `schemas/` | Pydantic request/response, validate đầu vào | `transaction_schema.py`, `agent_schema.py` |
| `routes/` | Endpoint + dependency (chuẩn RESTful) | `transaction_route.py`, `groq_route.py`, `admin_*_route.py` |
| `controllers/` | Cầu nối route ↔ service | `transaction_controller.py`, `debt/` |
| `services/` | Nghiệp vụ, chia module con theo domain | `debt/`, `inventory/`, `closing/`, `reports/`, `audio/`, `auth/` |
| `repositories/` | Truy cập dữ liệu | `debt/debt_query_repo.py`, `inventory/inventory_stock_repo.py` |
| `models/` | ORM entity | `transaction_model.py`, `debt_model.py` |
| `configs/` | Settings, DB, JWT, cookie, RBAC, Firebase, Cloudinary | `settings.py`, `database.py`, `jwt.py` |
| `middlewares/` | Ghi log hệ thống, giới hạn tần suất, header bảo mật, ép HTTPS | `system_log_middleware.py`, `security_middleware.py` |

Module nghiệp vụ lớn được tách theo kiểu **CQRS nhẹ**, ví dụ công nợ: `debt_command_repo` (ghi) / `debt_query_repo` (đọc) / `debt_paginated_repo` (phân trang); tồn kho: `inventory_lookup_repo` / `inventory_mutation_repo` / `inventory_stock_repo`.

---

## 🤖 Hệ thống AI Agent

AI Agent hoạt động theo mô hình **2 pha**: *Phân tích → Chờ xác nhận → Commit DB*. LLM **chỉ** phân loại intent và trích xuất thực thể; mọi quy tắc nghiệp vụ (tồn kho, giá, công nợ, cho phép/từ chối) do backend quyết định.

### Luồng xử lý

```text
[Giọng nói / Text]
      │  POST /api/v1/speech/transcriptions  →  POST /api/v1/agent/messages
      ▼
Audio Pipeline (services/audio)          FFmpeg decode 16kHz → VAD → khử nhiễu
      │                                   → lọc hallucination
      ▼
Groq Whisper large-v3-turbo              Speech-to-Text
      ▼
NormalizationService (ai/rag)            Regex + từ điển: số chữ, đơn vị, tiền tệ,
      │                                   phương ngữ (< 10ms, in-memory)
      ▼
LLM Qwen 27B (ai/llm, ai/prompts)        JSON: { intent, entities }
      ▼
Agent Orchestrator (ai/core/agent.py)
      ▼
IntentRouter (ai/core/router.py)         intent + alias → handler
      ▼
Intent Handler (ai/intents/<intent>/)
  ├─ validator.py   kiểm tra thực thể bắt buộc
  ├─ MCP tools      tra cứu sản phẩm, tồn kho, khách hàng, công nợ
  ├─ Business rules RESELLER / PRODUCER / SERVICE
  └─ payload.py     tính tiền bằng Decimal → draft payload
      ▼
status = waiting_confirmation            lưu SessionStoreService (TTL 10 phút)
      │
      │  POST /api/v1/agent/pending-action/confirmation   (hủy: DELETE /api/v1/agent/pending-action)
      ▼
AgentConfirmService                      validate lại payload người dùng sửa
      ▼
MCP / Service thực thi trong 1 DB transaction (atomic, rollback nếu lỗi)
  Transaction · Transaction_Detail · Inventory_Transaction · Debt / Debt_Payment
      ▼
DataLakeService (async)                  lưu audio, kết quả AI, diff người dùng sửa
```

**Nhập bằng biểu mẫu** (`POST /agent/form-drafts`, [app/ai/core/form_draft.py](app/ai/core/form_draft.py)): app gửi sẵn các trường, backend kiểm tra và tạo bản nháp giống giọng nói nhưng **không gọi LLM**, rồi đi tiếp cùng bước xác nhận.

### Thành phần

| Thư mục | Vai trò |
| :--- | :--- |
| [app/ai/core/](app/ai/core/) | `Agent` (orchestrator) và `IntentRouter` |
| [app/ai/intents/](app/ai/intents/) | Mỗi intent một thư mục: `handler.py`, `validator.py`, `payload.py` |
| [app/ai/mcp/](app/ai/mcp/) | 4 FastMCP server (`product`, `inventory`, `debt`, `expense`) + `client.py` (`call_mcp_tool`) gọi tool **in-process** qua chỉ mục tool → server |
| [app/ai/llm/](app/ai/llm/) | `groq_service.py` (STT + LLM), `groq_client_pool.py` (xoay vòng key khi bị giới hạn), `gemini_service.py` (STT Gemini) |
| [app/ai/models/](app/ai/models/) | Adapter model: Groq, Ollama, Llama local |
| [app/ai/prompts/](app/ai/prompts/) | System prompt cho intent, entity, output JSON |
| [app/ai/rag/](app/ai/rag/) | `normalization_service.py` + `knowledge/` (đơn vị, tiền tệ, phương ngữ) |
| [app/ai/evaluation/](app/ai/evaluation/) | Bộ đánh giá độ chính xác intent/entity trên dataset CSV |

### Intent được hỗ trợ

Nhánh `v1` hỗ trợ đúng 7 intent tài chính:

| Intent | Alias | Ý nghĩa |
| :--- | :--- | :--- |
| `ban_hang` | – | Bán hàng |
| `mua_hang` | `nhap_hang` | Mua / nhập hàng |
| `chi_phi` | `chi_tien` | Chi phí hoạt động |
| `khach_ghi_no` | `ghi_no_khach_hang` | Khách ghi nợ |
| `thu_no_khach` | `thu_no_khach_hang` | Thu nợ khách |
| `ghi_no_nha_cung_cap` | `ghi_no_ncc`, `ncc_ghi_no` | Ghi nợ nhà cung cấp |
| `tra_no_nha_cung_cap` | `tra_no_ncc`, `thu_no_nha_cung_cap` | Trả nợ nhà cung cấp |

Bán hoặc nhập hàng trả trước một phần thì phần còn lại tự ghi thành công nợ. Câu ngoài 7 nhóm trên trả về `unknown_intent`. Quản lý sản phẩm, kho và báo cáo dùng API / màn hình tương ứng, không qua giọng nói.

### Quy tắc nghiệp vụ theo loại hình kinh doanh

| `business_type` | `product_type` | Khi bán (`ban_hang`) |
| :--- | :--- | :--- |
| `RESELLER` | `RESALE` | Bắt buộc đủ tồn kho, nếu thiếu → `INSUFFICIENT_STOCK`; tạo `Inventory_Transaction OUT` (có khóa dòng chống race condition) |
| `PRODUCER` | `FINISHED_GOOD` | Được bán khi tồn = 0 (làm theo đơn) |
| `PRODUCER` | `RAW_MATERIAL` | Không được bán → `cannot_sell_raw_material` |
| `SERVICE` | – | Bỏ qua kiểm tra kho, không tạo phiếu xuất |

---

## 📂 Cấu trúc thư mục

```text
BE/
├── app/
│   ├── main.py                 # Khởi tạo FastAPI, lifespan, middleware, đăng ký router
│   ├── api/                    # Endpoint STT (stt.py)
│   ├── ai/                     # AI Agent: core, intents, mcp, llm, prompts, rag, evaluation
│   ├── configs/                # settings, database, jwt, cookie, roles, permissions, firebase...
│   ├── controllers/            # Điều phối request → service
│   ├── middlewares/            # System log, rate limit, security headers, ép HTTPS
│   ├── models/                 # SQLAlchemy ORM models
│   ├── repositories/           # Data access (debt/, inventory/ tách đọc/ghi)
│   ├── routes/                 # Endpoint người dùng + admin_* + WebSocket (reports/)
│   ├── schemas/                # Pydantic schemas
│   ├── services/               # Business logic
│   │   ├── audio/              #   Pipeline xử lý âm thanh (decoder, VAD, noise, hallucination)
│   │   ├── auth/               #   Đăng ký, đăng nhập, mật khẩu, hồ sơ, khóa tài khoản
│   │   ├── closing/            #   Chốt sổ: action, query, guard, email báo cáo
│   │   ├── debt/               #   Công nợ khách hàng / NCC, cấn trừ FIFO
│   │   ├── inventory/          #   Biến động & kiểm tra tồn kho
│   │   ├── reports/            #   Báo cáo doanh thu, mua hàng, chi phí, công nợ, live
│   │   ├── agent_confirm_service.py, session_store_service.py, data_lake_service.py
│   │   └── *_scheduler / *_cleanup / *_reminder_service.py   # Tác vụ nền
│   └── utils/                  # Hàm dùng chung: ngày nói, định dạng, tìm kiếm tiếng Việt, khung giờ nhắc
├── alembic/                    # Migration schema DB
├── data_lake/                  # Dữ liệu huấn luyện AI: raw · processed · dataset
├── deploy/nginx/               # Cấu hình Nginx + script tạo chứng chỉ tự ký
├── scripts/                    # run_migrations, seed_rbac, tiện ích bảo trì
├── tests/                      # Pytest, chỉ có trên máy dev (nằm trong .gitignore)
├── test_api/                   # Bộ test API end-to-end (Playwright)
├── Dockerfile · docker-compose.yml · docker-entrypoint.sh
├── requirements.txt · requirements-dev.txt
├── RUN.md                      # Hướng dẫn chạy chi tiết
├── STATUS.md
└── README.md
```

---

## 🗄️ Cơ sở dữ liệu

Các bảng chính:

| Nhóm | Bảng |
| :--- | :--- |
| Người dùng & phân quyền | `User`, `Store`, `Role`, `Permission`, `Refresh_Token`, `OTP_Code`, lịch sử khóa tài khoản |
| Danh mục | `Product`, `Category`, `Customer`, `Supplier`, `Account` |
| Giao dịch | `Transaction`, `Transaction_Detail`, `Inventory_Transaction` |
| Công nợ | `Debt` (`RECEIVABLE` / `PAYABLE`), `Debt_Payment` |
| Chốt sổ | `closing_period`, `closing_transaction`, `closing_report`, `closing_setting` |
| AI & giọng nói | `Intent`, `Voice_Record`, `User_Correction`, `User_Pending_Confirmation` |
| Hệ thống | `system_logs` |

Enum cố định theo ERD:
- `payment_status`: `PAID`, `PARTIAL`, `PENDING`
- `Inventory_Transaction.inventory_type`: `IN`, `OUT`, `DAMAGE`, `ADJUSTMENT`
- `User.business_type`: `RESELLER`, `PRODUCER`, `SERVICE`
- `Product.product_type`: `RESALE`, `RAW_MATERIAL`, `FINISHED_GOOD`

Nguyên tắc dữ liệu:
- **Multi-tenant**: mọi truy vấn đều lọc theo `user_id` của người đăng nhập.
- **Atomic**: giao dịch + chi tiết + phiếu kho + công nợ được commit trong cùng một session, lỗi thì rollback toàn bộ.
- **Soft-delete** sản phẩm đã có lịch sử (`is_active = False`).
- **Chốt sổ**: không ghi giao dịch mới lùi ngày vào kỳ đã chốt (mã lỗi `PERIOD_CLOSED`).

Migration được quản lý bằng **Alembic** (`alembic/versions/`) và chạy tự động qua `scripts/run_migrations.py` khi container khởi động.

---

## 🔐 Bảo mật & phân quyền

- **Xác thực**: JWT access token (mặc định 15 phút) + refresh token (mặc định 15 ngày, lưu DB). Token được đọc theo thứ tự: cookie HttpOnly → header `Authorization: Bearer` → query `?token=` (dùng cho WebSocket).
- **Đăng nhập**: email/mật khẩu (bcrypt), Google OAuth (Web/iOS/Android), OTP qua email cho đăng ký, quên mật khẩu và mở khóa tài khoản. Liên kết Google vào tài khoản chưa xác minh email sẽ bỏ mật khẩu đã đặt trước và thu hồi các phiên cũ.
- **Khóa tài khoản**: sai mật khẩu liên tiếp `MAX_FAILED_LOGIN_ATTEMPTS` lần (mặc định 3) thì khóa, mở lại bằng OTP; Admin xem được lịch sử khóa.
- **Giới hạn tần suất** theo IP (mặc định mỗi 60 giây): mỗi API đăng nhập / OTP 10, đổi mật khẩu 5, AI 30, còn lại 300 request; vượt quá trả `429`. Chỉnh bằng `RATE_LIMIT_*`.
- **RBAC**: các vai trò mặc định `ADMIN`, `OWNER`, `STAFF`, Admin tạo thêm được; quyền dạng `module:action` (`product:read`, `debt:manage`, `voice:use`...) khai báo trong [app/configs/permissions.py](app/configs/permissions.py), tự đồng bộ vào DB khi khởi động. Endpoint dùng `Depends(require_permission("..."))`; mỗi intent AI cũng được ánh xạ tới quyền tương ứng (`INTENT_PERMISSIONS`).
- **Quyền luôn đọc từ DB**, không tin claim `role` trong token.
- **Audit**: `SystemLogMiddleware` ghi log vào `system_logs` theo mức của từng chức năng (`SYSTEM_LOG_FEATURES` hoặc trang System Logs của Admin, chi tiết ở [RUN.md](RUN.md)). Mặc định API mobile ghi hết, API admin không ghi.

---

## ⏱️ Tác vụ nền & Realtime

| Thành phần | Chức năng |
| :--- | :--- |
| `ClosingScheduler` | Tự động chốt sổ theo lịch riêng cho từng kỳ ngày / tháng / quý / năm, gửi email báo cáo |
| `TokenCleanupScheduler` | Dọn refresh token hết hạn |
| `NotificationCleanupScheduler` | Dọn thông báo cũ |
| `InactivityReminderScheduler` | Nhắc người dùng không mở app 7 ngày (FCM push) |
| `DebtReminderScheduler` | Nhắc công nợ quá hạn mỗi ngày (mặc định quá 7 ngày, nhắc lại sau 3 ngày), tắt bằng `DEBT_REMINDER_ENABLED=false` |
| `StockAlertService` | Cảnh báo sản phẩm sắp hết hàng |
| WebSocket `/ws/reports`, `/ws/dashboard`, `/ws/closing` | Đẩy số liệu doanh thu, chi phí, công nợ, tồn kho và trạng thái chốt sổ theo thời gian thực |
| WebSocket `/ws/admin` | Báo cho trang Admin biết dữ liệu vừa đổi để tự tải lại |

> Các tác vụ nền chạy ngay khi server khởi động và có thể gửi email / push thật. Khi chạy thử, đừng trỏ vào DB thật.

---

## 🌐 Nhóm API chính

API theo chuẩn **RESTful**, tất cả dưới tiền tố `/api/v1`:
- tên tài nguyên là danh từ số nhiều, kebab-case; hành động thể hiện qua HTTP method (không có động từ trong URL);
- tài nguyên con lồng theo cha (`/customers/{id}/debts`), lọc/tìm kiếm bằng query (`/products?name=`);
- đổi trạng thái bằng `PATCH` lên chính tài nguyên (`PATCH /closing-periods/{id}` `{ "status": "OPEN" }`);
- tạo mới trả `201 Created`; tài nguyên của người đang đăng nhập nằm dưới `/users/me`.

Danh sách đầy đủ và schema xem Swagger tại `/docs` khi server đang chạy.

| Nhóm | Endpoint |
| :--- | :--- |
| Auth | `POST /auth/register`, `/auth/login`, `/auth/google`, `/auth/refresh`, `/auth/logout`, `/auth/otp`, `/auth/otp/verification`, `/auth/password-reset` |
| Người dùng hiện tại | `GET/PATCH /users/me`, `GET /users/me/permissions`, `PUT /users/me/password`, `POST /users/me/devices`, `POST /users/me/devices/unregister` |
| Giọng nói & AI | `POST /speech/transcriptions?provider=groq\|gemini`, `POST /agent/messages`, `POST /agent/form-drafts`, `POST /agent/pending-action/confirmation`, `DELETE /agent/pending-action` |
| Sản phẩm | `GET/POST /products` (`?name=`), `GET/PUT/DELETE /products/{id}`, `GET/POST /products/{id}/inventory-transactions`, `POST /products/{id}/stock-counts` |
| Kho | `GET /inventory/items`, `GET /inventory/alerts`, `GET /inventory/stock` |
| Bán / mua | `POST /sales`, `POST /purchases` |
| Giao dịch | `GET/POST /transactions`, `GET/PUT/DELETE /transactions/{id}` |
| Khách hàng / NCC | `/customers`, `/suppliers` (CRUD), `GET/POST /customers/{id}/debts`, `POST /customers/{id}/debt-payments` (tương tự cho `/suppliers`) |
| Công nợ | `GET /debts` (`?direction=RECEIVABLE\|PAYABLE`), `GET /debts/summary`, `GET/PATCH/DELETE /debts/{id}`, `GET/POST /debts/{id}/payments` |
| Báo cáo | `GET /reports/summary`, `/reports/sales`, `/reports/purchases`, `/reports/expenses`, `/reports/debts`, `/reports/inventory`, `/reports/live`, `/reports/transactions[/{id}]` |
| Chốt sổ | `GET/POST /closing-periods`, `POST /closing-periods/preview`, `GET/PATCH /closing-periods/{id}`, `GET /closing-periods/{id}/transactions`, `GET/PUT /closing-settings`, `GET /closing-reports`, `POST /closing-reports/{id}/deliveries` |
| Thông báo | `GET/DELETE /notifications`, `PATCH/DELETE /notifications/{id}` |
| Admin | `/admin/dashboard`, `/admin/users`, `/admin/products`, `/admin/transactions`, `/admin/voice-records`, `/admin/datasets`, `/admin/rbac/roles`, `/admin/rbac/permissions`, `/admin/system-logs`, `/admin/realtime/stream` |
| WebSocket | `/ws/reports`, `/ws/dashboard`, `/ws/closing`, `/ws/admin` |

---

## ⚙️ Cài đặt & chạy

### Yêu cầu
- Python 3.10+ (Docker dùng 3.11)
- MySQL 8 hoặc TiDB Cloud
- FFmpeg (cho audio pipeline)
- Redis (tùy chọn)
- File `firebase-service-account.json` (bắt buộc, xem mục 2)

### 1. Môi trường ảo & thư viện

```bash
python -m venv .venv
# Windows
.venv\Scripts\activate
# Linux / macOS
source .venv/bin/activate

pip install -r requirements.txt
```

### 2. Tạo file `.env`

```env
APP_ENV=development
CORS_ORIGINS=http://localhost:3000,http://localhost:5173

# Database: local (MySQL trên máy) | tidb (TiDB Cloud, mặc định)
DB_MODE=local
MYSQL_LOCAL_URL=mysql+pymysql://user:password@127.0.0.1:3306/voicecashbook
# Luôn phải khai báo, kể cả khi DB_MODE=local
MYSQL_TRACKER_URL=mysql+pymysql://user:password@host:4000/voicecashbook

# JWT (bắt buộc)
JWT_SECRET_KEY=change-me
ACCESS_TOKEN_EXPIRE_MINUTES=15
REFRESH_TOKEN_EXPIRE_DAYS=15

# AI
ACTIVE_AI_MODEL=qwen_27b
GROQ_API_KEY=
# Key phụ, thêm _3, _4... để xoay vòng khi bị giới hạn
GROQ_API_KEY_2=
# Chỉ cần khi dùng STT Gemini
GEMINI_API_KEY=

# Tùy chọn
# Thư mục dist bản web của app mobile, BE phục vụ ở /
WEB_DIST_DIR=
DEBT_REMINDER_ENABLED=true
REDIS_URL=
GOOGLE_CLIENT_ID=
GOOGLE_WEB_CLIENT_ID=
GOOGLE_IOS_CLIENT_ID=
GOOGLE_ANDROID_CLIENT_ID=
SMTP_HOST=
SMTP_PORT=587
SMTP_USERNAME=
SMTP_PASSWORD=
SMTP_FROM_EMAIL=
SMTP_FROM_NAME=
CLOUDINARY_NAME=
CLOUDINARY_API_KEY=
CLOUDINARY_API_SECRET=
```

Mẫu trống ở [.env.example](.env.example).

- **Hai DB không tự đồng bộ**: `DB_MODE` chỉ chọn một bên. `DB_MODE=local` mà thiếu `MYSQL_LOCAL_URL` thì server báo lỗi khi khởi động.
- **`firebase-service-account.json` phải có ở thư mục gốc**: file được đọc ngay khi khởi động, thiếu thì server không chạy (kể cả khi không dùng push).
- Ở nhánh `v1`, đặt `ACTIVE_AI_MODEL=vllm:...` sẽ tự quay về Qwen 27B trên Groq.
- **Không commit `.env` và file Firebase lên Git.**

### 3. Migration & dữ liệu RBAC

```bash
python scripts/run_migrations.py
python scripts/seed_rbac.py      # nếu cần seed lại role/permission
```

### 4. Chạy server

```bash
uvicorn app.main:app --reload
uvicorn app.main:app --host 0.0.0.0 --port 8000   # cho điện thoại cùng Wi-Fi gọi vào
```

| Địa chỉ | Mô tả |
| :--- | :--- |
| http://127.0.0.1:8000/docs | Swagger UI |
| http://127.0.0.1:8000/redoc | ReDoc |
| http://127.0.0.1:8000/health | Health check |

### 5. Chạy bằng Docker

```bash
sh deploy/nginx/gen-self-signed.sh <domain>   # chứng chỉ thử nghiệm; production dùng Let's Encrypt
docker compose up -d --build
```

Compose chạy 2 container: API (chỉ mở trong mạng nội bộ) và Nginx nhận HTTPS ở cổng 80 / 443. Cần `fullchain.pem`, `privkey.pem` trong `deploy/nginx/certs/` và `firebase-service-account.json` ở thư mục gốc. Container mặc định dùng TiDB dù `.env` đặt `DB_MODE=local`; đổi bằng `DB_MODE_DEPLOY`. Production cần đặt `CORS_ORIGINS` đúng domain Admin.

Container chạy user non-root, tự chạy migration trước khi khởi động Uvicorn 4 worker. Log và Data Lake được mount ra volume `app_logs`, `app_data_lake`, `app_runtime`.

### 6. Phục vụ luôn bản web

Build bản web ở repo mobile (`npx expo export --platform web`), rồi đặt `WEB_DIST_DIR` trỏ tới thư mục `dist` và khởi động lại. Web ở `/` và API ở `/api/v1` dùng chung một địa chỉ nên không vướng CORS.

---

## 🧪 Kiểm thử

```bash
pip install -r requirements-dev.txt
pytest tests/                                    # unit/integration (tests/ không nằm trong Git)
python -m app.ai.evaluation.run_evaluation       # đánh giá độ chính xác AI
```

Bộ test API end-to-end nằm trong [test_api/](test_api/).

---

## 📝 Quy ước phát triển

- **Controller** không chứa nghiệp vụ; **service** chứa nghiệp vụ; **repository** là nơi duy nhất truy vấn DB.
- Mọi truy vấn phải có điều kiện `user_id` (multi-tenant).
- Tiền tệ tính bằng `Decimal`, không tin số liệu tính sẵn từ client.
- Không đưa logic kiểm tra tồn kho/số dư vào prompt LLM.
- Thêm intent mới: `validator.py` → `payload.py` → `handler.py` → đăng ký trong `router.py` → xử lý confirm trong `agent_confirm_service.py` / `groq_route.py`.
- Thay đổi schema DB phải đi kèm migration Alembic.
