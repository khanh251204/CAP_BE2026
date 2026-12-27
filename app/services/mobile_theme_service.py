"""
Quản lý theme của app mobile (bảng App_Setting, khoá "mobile_theme").

Admin chọn theme nào được hiện trong app và theme mặc định. Người dùng đã tự chọn theme thì app giữ lựa chọn đó,
trừ khi theme bị tắt; app lo phần này, server chỉ lưu và trả cấu hình.
"""
from typing import Any, Dict, List, Optional

from sqlalchemy.orm import Session

from app.models.app_setting_model import AppSetting

MOBILE_THEME_KEY = "mobile_theme"

# Mã phải trùng ThemeColor trong app (src/contexts/ThemeContext.tsx). Thêm theme mới trong app thì thêm ở đây.
THEMES: List[Dict[str, str]] = [
    {"code": "green", "label": "Xanh lá", "color": "#16A34A"},
    {"code": "orange", "label": "Cam", "color": "#EA580C"},
    {"code": "mono", "label": "Đen trắng", "color": "#0F0F0F"},
    {"code": "noel", "label": "Giáng sinh", "color": "#15603A"},
    {"code": "tet", "label": "Tết", "color": "#C8102E"},
]
THEME_CODES = [t["code"] for t in THEMES]
FALLBACK_THEME = "green"


class MobileThemeError(ValueError):
    """Cấu hình theme không hợp lệ."""


def _validate(default_theme: Any, enabled_themes: Any) -> Dict[str, Any]:
    if not isinstance(enabled_themes, list) or not enabled_themes:
        raise MobileThemeError("Phải bật ít nhất một theme")
    unknown = [c for c in enabled_themes if c not in THEME_CODES]
    if unknown:
        raise MobileThemeError(f"Theme không tồn tại: {unknown[0]}")
    if default_theme not in enabled_themes:
        raise MobileThemeError("Theme mặc định phải là một theme đang bật")
    # Giữ thứ tự hiển thị cố định, bỏ trùng
    return {"default_theme": default_theme, "enabled_themes": [c for c in THEME_CODES if c in enabled_themes]}


def _row(db: Session) -> Optional[AppSetting]:
    return db.query(AppSetting).filter(AppSetting.setting_key == MOBILE_THEME_KEY).first()


def _config(row: Optional[AppSetting]) -> Dict[str, Any]:
    """
    Chưa lưu lần nào hoặc dữ liệu hỏng: bật mọi theme, mặc định xanh lá (như app trước khi có tính năng này).
    Bỏ qua mã theme lạ: v1.2 và v2 có thể dùng chung DB nhưng danh sách theme khác nhau.
    """
    value = row.value if row and isinstance(row.value, dict) else {}
    stored = value.get("enabled_themes")
    enabled = [c for c in THEME_CODES if c in stored] if isinstance(stored, list) else []
    enabled = enabled or list(THEME_CODES)
    default = value.get("default_theme")
    if default not in enabled:
        default = FALLBACK_THEME if FALLBACK_THEME in enabled else enabled[0]
    return {"default_theme": default, "enabled_themes": enabled}


def get_config(db: Session) -> Dict[str, Any]:
    return _config(_row(db))


def read_admin(db: Session) -> Dict[str, Any]:
    row = _row(db)
    config = _config(row)
    return {
        "default_theme": config["default_theme"],
        "themes": [{**t, "enabled": t["code"] in config["enabled_themes"]} for t in THEMES],
        "updated_at": row.updated_at.isoformat() if row and row.updated_at else None,
        "updated_by": row.updated_by if row else None,
    }


def save_config(db: Session, default_theme: str, enabled_themes: List[str], user_id: Optional[int]) -> Dict[str, Any]:
    value = _validate(default_theme, enabled_themes)
    row = _row(db)
    if row:
        row.value = value
        row.updated_by = user_id
    else:
        db.add(AppSetting(setting_key=MOBILE_THEME_KEY, value=value, updated_by=user_id))
    db.commit()
    return read_admin(db)
