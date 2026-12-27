"""
Centralized Application Settings using Pydantic BaseSettings.
Loads from environment variables and .env file.
"""
from datetime import date
from typing import Optional
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore"
    )

    # 1. Environment & Server
    APP_ENV: str = Field("development", description="Environment: development, staging, production")
    ENVIRONMENT: Optional[str] = Field(None, description="Environment alias for deployment (e.g. production)")
    DEMO_PAYMENT_ENABLED: bool = Field(False, description="Cho phép thanh toán gói AI mô phỏng (không thu tiền); luôn tắt ở production")
    AI_TRIAL_DAYS: int = Field(14, ge=0, description="Số ngày dùng thử AI cho tài khoản chưa gán gói; 0 = không giới hạn")
    AI_TRIAL_STARTS_ON: Optional[date] = Field(None, description="Ngày bắt đầu áp dụng dùng thử (YYYY-MM-DD); tài khoản cũ tính từ ngày này. Để trống = chưa áp dụng")
    CORS_ORIGINS: str = Field(
        "http://localhost:3000,http://localhost:5173,http://127.0.0.1:3000,http://127.0.0.1:5173",
        description="Comma-separated list of allowed CORS origins"
    )
    REDIS_URL: Optional[str] = Field(None, description="Optional Redis connection URL for distributed caching/sessions")

    # 2. Database Connection
    MYSQL_TRACKER_URL: str = Field(
        ...,
        description="MySQL / TiDB database connection URL"
    )

    # Thư mục bản web của app mobile (`npx expo export --platform web` -> dist). Đặt thì BE trả luôn
    # trang web ở "/", web và API dùng chung một địa chỉ (vd. một đường ngrok). Để trống: "/" trả JSON như cũ.
    WEB_DIST_DIR: Optional[str] = Field(None, description="Thư mục dist bản web, BE phục vụ ở /")

    # 3. AI Service Keys
    GROQ_API_KEY: Optional[str] = Field(None, description="Groq API Key for Whisper STT and LLM")
    GROQ_API_KEY_2: Optional[str] = Field(None, description="Groq API Key dự phòng, dùng khi GROQ_API_KEY lỗi")
    GEMINI_API_KEY: Optional[str] = Field(None, description="Google Gemini API Key")
    ACTIVE_AI_MODEL: str = Field(
        "qwen",
        description="Model LLM đang kích hoạt: qwen | groq_120b | vllm:voicecash-4b | local:<model>"
    )
    AI_FALLBACK_MODEL: Optional[str] = Field(
        None,
        description="Model dự phòng khi model chính lỗi (vd. GPU thuê tắt): cùng cú pháp ACTIVE_AI_MODEL, vd qwen_27b. Trống = không dự phòng"
    )
    AI_FALLBACK_COOLDOWN_SECONDS: float = Field(
        120,
        description="Sau khi model chính lỗi, đi thẳng sang dự phòng trong bấy nhiêu giây rồi mới thử lại model chính"
    )

    # 3a. Remote GPU Server (vLLM 4B + LoRA/Merged Fine-tune)
    VLLM_BASE_URL: str = Field(
        "http://127.0.0.1:8000/v1",
        description="Endpoint OpenAI-compatible của vLLM server (dùng 127.0.0.1:8000/v1 khi qua SSH Tunnel)"
    )
    VLLM_API_KEY: Optional[str] = Field(
        None,
        description="API Key xác thực với vLLM server (--api-key)"
    )
    VLLM_MODEL: str = Field(
        "voicecash-4b",
        description="Tên model mặc định trên vLLM server (khớp --served-model-name hoặc --lora-modules)"
    )
    VLLM_TIMEOUT: int = Field(
        60,
        description="Timeout (giây) khi gọi vLLM server"
    )

    # 3b. Local Fine-tuned Whisper STT (tắt mặc định để gọi thẳng Groq Whisper trên máy CPU; bật LOCAL_STT_ENABLED=true khi chạy server GPU/CT2)
    LOCAL_STT_ENABLED: bool = Field(
        False,
        description="Bật Local Fine-tuned Whisper STT (3 miền) ưu tiên trước Groq Whisper API"
    )
    LOCAL_STT_BASE_MODEL: str = Field(
        "openai/whisper-large-v3-turbo",
        description="Base model HuggingFace khi chạy trực tiếp từ LoRA adapter"
    )
    LOCAL_STT_MODEL_PATH: Optional[str] = Field(
        None,
        description="Đường dẫn thư mục model đã merge hoặc CTranslate2 (ưu tiên nếu có)"
    )
    LOCAL_STT_ADAPTER_PATH: Optional[str] = Field(
        None,
        description="Đường dẫn thư mục LoRA adapter (mặc định: finetune_whisper_turbo/whisper_turbo_voicecash_lora_v2)"
    )
    LOCAL_STT_DEVICE: str = Field("auto", description="Device chạy Local STT: auto | cuda | cpu")
    LOCAL_STT_COMPUTE_TYPE: str = Field("auto", description="Compute type CT2: auto | float16 | int8 | float32")
    LOCAL_STT_FALLBACK_GROQ: bool = Field(
        True,
        description="Tự động fallback sang Groq Whisper API nếu Local STT gặp lỗi"
    )

    # 4. JWT & Auth Configuration
    JWT_SECRET_KEY: str = Field(..., description="Secret key for signing JWT tokens")
    JWT_ALGORITHM: str = Field("HS256", description="Algorithm for JWT signing")
    ACCESS_TOKEN_EXPIRE_MINUTES: int = Field(15, description="Access token lifespan in minutes")
    REFRESH_TOKEN_EXPIRE_DAYS: int = Field(15, description="Refresh token lifespan in days")
    PASSWORD_RESET_EXPIRE_MINUTES: int = Field(10, description="Password reset token expiration in minutes")

    # 5. Cookie Configuration
    JWT_ACCESS_COOKIE_NAME: str = Field("access_token", description="Cookie name for access token")
    JWT_COOKIE_NAME: str = Field("refresh_token", description="Cookie name for refresh token")
    JWT_COOKIE_HTTPONLY: bool = Field(True, description="Enforce HttpOnly flag on auth cookies")
    JWT_COOKIE_SECURE: bool = Field(False, description="Enforce Secure flag on auth cookies (HTTPS only)")
    JWT_COOKIE_SAMESITE: str = Field("lax", description="SameSite policy: lax, strict, none")

    # 6. OTP Configuration
    OTP_EXPIRE_MINUTES: int = Field(5, description="OTP code lifespan in minutes")
    OTP_RESEND_COOLDOWN_SECONDS: int = Field(60, description="Cooldown between OTP requests in seconds")

    # 7. Google OAuth Keys
    GOOGLE_CLIENT_ID: Optional[str] = Field(None, description="Google OAuth Web Client ID")
    GOOGLE_IOS_CLIENT_ID: Optional[str] = Field(None, description="Google OAuth iOS Client ID")
    GOOGLE_WEB_CLIENT_ID: Optional[str] = Field(None, description="Google OAuth Web Client ID")
    GOOGLE_ANDROID_CLIENT_ID: Optional[str] = Field(None, description="Google OAuth Android Client ID")

    # 8. SMTP Email Configuration
    SMTP_HOST: Optional[str] = Field(None, description="SMTP server hostname")
    SMTP_PORT: int = Field(587, description="SMTP server port")
    SMTP_USERNAME: Optional[str] = Field(None, description="SMTP username/email")
    SMTP_PASSWORD: Optional[str] = Field(None, description="SMTP application password")
    SMTP_FROM_EMAIL: Optional[str] = Field(None, description="Sender email address")
    SMTP_FROM_NAME: str = Field("VoiceCashBook", description="Sender display name")

    # 9. Cloudinary Storage Configuration
    CLOUDINARY_NAME: Optional[str] = Field(None, description="Cloudinary cloud name")
    CLOUDINARY_API_KEY: Optional[str] = Field(None, description="Cloudinary API key")
    CLOUDINARY_API_SECRET: Optional[str] = Field(None, description="Cloudinary API secret")

    @property
    def is_production(self) -> bool:
        env_val = (self.ENVIRONMENT or self.APP_ENV or "").strip().lower()
        return env_val == "production"

    @property
    def cookie_secure(self) -> bool:
        """Enforces Secure=True if in production environment or explicitly enabled."""
        return self.is_production or bool(self.JWT_COOKIE_SECURE)

    @property
    def cors_origins_list(self) -> list[str]:
        """Returns parsed list of allowed CORS origins."""
        if not self.CORS_ORIGINS:
            return ["http://localhost:3000", "http://localhost:5173", "http://127.0.0.1:3000", "http://127.0.0.1:5173"]
        return [origin.strip() for origin in self.CORS_ORIGINS.split(",") if origin.strip()]


# Global singleton instance
settings = Settings()
