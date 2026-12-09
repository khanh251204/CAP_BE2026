from typing import Dict, Any, List
from datetime import datetime, time
from sqlalchemy.orm import Session
from fastapi import HTTPException

from app.models.closing_setting_model import ClosingSetting


# Mỗi user có tối đa 1 dòng cho mỗi chu kỳ; dòng is_active là lịch đang bật.
PERIOD_ORDER = ["DAY", "MONTH", "QUARTER", "YEAR"]
# Chu kỳ luôn trả về cho app (QUARTER chỉ trả khi user đã từng đặt)
DEFAULT_PERIODS = ["DAY", "MONTH", "YEAR"]
# Cấu hình dùng chung cho mọi chu kỳ (ghi giống nhau ở tất cả các dòng)
SHARED_FIELDS = ["auto_close", "send_report", "report_channel", "timezone"]
DEFAULT_TIME = time(23, 0, 0)


class ClosingSettingService:
    @classmethod
    def get_closing_settings(cls, db: Session, user_id: int) -> Dict[str, Any]:
        """
        GET /closing-settings: Lấy cấu hình tự động chốt sổ.
        `schedules` là lịch riêng của từng chu kỳ; các trường phẳng giữ cho app cũ.
        """
        rows = cls._load_rows(db, user_id)
        if not rows:
            rows = {"DAY": cls._new_row(db, user_id, "DAY", is_active=True)}
            db.commit()
            db.refresh(rows["DAY"])

        setting = cls._primary(rows)
        schedules = []
        for period_type in PERIOD_ORDER:
            row = rows.get(period_type)
            if row is None and period_type not in DEFAULT_PERIODS:
                continue
            schedules.append({
                "period_type": period_type,
                "closing_time": (row.closing_time if row else DEFAULT_TIME).strftime("%H:%M:%S"),
                "enabled": bool(row and row.is_active),
            })

        return {
            "setting_id": setting.setting_id,
            "user_id": setting.user_id,
            "period_type": setting.period_type,
            "closing_time": setting.closing_time.strftime("%H:%M:%S"),
            "auto_close": setting.auto_close,
            "send_report": setting.send_report,
            "report_channel": setting.report_channel,
            "timezone": setting.timezone,
            "is_active": setting.is_active,
            "schedules": schedules,
        }

    @classmethod
    def update_closing_settings(
        cls,
        db: Session,
        user_id: int,
        update_data: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        PUT /closing-settings: Cập nhật cấu hình tự động chốt sổ.
        - Có `schedules`: bật/tắt và đặt giờ riêng cho từng chu kỳ.
        - Không có `schedules` (app cũ): `period_type` là chu kỳ duy nhất được bật.
        """
        # Kiểm tra đầu vào trước khi đụng vào DB
        changes: List[tuple] = [
            (
                cls._parse_period(item.get("period_type")),
                cls._parse_time(item.get("closing_time")),
                item.get("enabled"),
            )
            for item in update_data.get("schedules") or []
        ]
        legacy_period = update_data.get("period_type")
        legacy_period = cls._parse_period(legacy_period) if legacy_period is not None else None
        legacy_time = cls._parse_time(update_data.get("closing_time"))

        rows = cls._load_rows(db, user_id)
        if not rows:
            first = legacy_period or "DAY"
            rows = {first: cls._new_row(db, user_id, first, is_active=not changes)}
        template = cls._primary(rows)

        def row_for(period_type: str) -> ClosingSetting:
            if period_type not in rows:
                rows[period_type] = cls._new_row(db, user_id, period_type, is_active=False, template=template)
            return rows[period_type]

        if update_data.get("schedules") is not None:
            for period_type, closing_time, enabled in changes:
                row = row_for(period_type)
                if closing_time is not None:
                    row.closing_time = closing_time
                if enabled is not None:
                    row.is_active = enabled
        else:
            target = row_for(legacy_period) if legacy_period else template
            if legacy_period:
                for row in rows.values():
                    row.is_active = row is target
            if legacy_time is not None:
                target.closing_time = legacy_time
            if update_data.get("is_active") is not None:
                target.is_active = update_data["is_active"]

        for row in rows.values():
            for field in SHARED_FIELDS:
                value = update_data.get(field)
                if value is not None:
                    setattr(row, field, value)
            row.updated_at = datetime.now()

        db.commit()
        return cls.get_closing_settings(db, user_id)

    @staticmethod
    def _load_rows(db: Session, user_id: int) -> Dict[str, ClosingSetting]:
        rows: Dict[str, ClosingSetting] = {}
        query = db.query(ClosingSetting).filter(ClosingSetting.user_id == user_id)
        for row in query.order_by(ClosingSetting.setting_id).all():
            rows.setdefault(row.period_type, row)
        return rows

    @staticmethod
    def _primary(rows: Dict[str, ClosingSetting]) -> ClosingSetting:
        """Lịch đại diện cho các trường phẳng: chu kỳ đang bật ngắn nhất."""
        ordered = [rows[p] for p in PERIOD_ORDER if p in rows]
        return next((r for r in ordered if r.is_active), ordered[0])

    @staticmethod
    def _new_row(db: Session, user_id: int, period_type: str, is_active: bool, template: ClosingSetting = None):
        shared = {"auto_close": False, "send_report": True, "report_channel": "EMAIL", "timezone": "Asia/Ho_Chi_Minh"}
        if template is not None:
            shared = {field: getattr(template, field) for field in SHARED_FIELDS}
        row = ClosingSetting(
            user_id=user_id,
            period_type=period_type,
            closing_time=DEFAULT_TIME,
            is_active=is_active,
            **shared,
        )
        db.add(row)
        return row

    @staticmethod
    def _parse_period(value) -> str:
        period_type = str(value or "").upper()
        if period_type not in PERIOD_ORDER:
            raise HTTPException(status_code=400, detail="period_type không hợp lệ.")
        return period_type

    @staticmethod
    def _parse_time(value):
        if value is None:
            return None
        t_str = value.strip()
        if len(t_str.split(":")) == 2:
            t_str += ":00"
        try:
            return datetime.strptime(t_str, "%H:%M:%S").time()
        except ValueError:
            raise HTTPException(status_code=400, detail="closing_time phải có format HH:MM hoặc HH:MM:SS.")
