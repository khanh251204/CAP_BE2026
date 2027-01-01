# app/routes/subscription_route.py
"""
Gói dịch vụ AI cho app: xem gói + thanh toán MÔ PHỎNG (không trừ tiền thật).

Xem gói: ai ghi sổ bằng AI cũng xem được. Mua gói: chỉ chủ cửa hàng.
Bản này chỉ để demo: chủ bấm xác nhận là mở được gói. Vì vậy API mua chỉ chạy khi
`DEMO_PAYMENT_ENABLED=true` và không phải production. Thanh toán thật phải xác minh giao dịch với
ngân hàng / Google / Apple trước khi mở gói.
"""
from datetime import datetime
from typing import Any, Dict, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.configs.database import get_db
from app.configs.jwt import get_current_user_id, require_permission, require_store_owner
from app.configs.settings import settings
from app.services import ai_feature_service as ai
from app.services.ai_usage_service import get_usage
from app.services.system_log_service import log_event

router = APIRouter(tags=["Subscription"])

PaymentProvider = Literal["demo", "google_play", "app_store"]
DURATION_DAYS = {"monthly": 30, "yearly": 365}
# Gói năm tính tiền 10 tháng
PRICE_MONTHS = {"monthly": 1, "yearly": 10}


class DemoSubscribeRequest(BaseModel):
    plan_code: str = Field(..., min_length=1, max_length=64)
    billing_cycle: Literal["monthly", "yearly"] = "monthly"
    # Kênh mua: app iOS → app_store, Android → google_play, web → demo. Cả ba đều mô phỏng, không thu tiền
    payment_provider: PaymentProvider = "demo"


def store_product_id(plan_code: str, cycle: str) -> str:
    """Mã khai báo trên App Store Connect / Google Play Console, dùng chung hai cửa hàng."""
    # App Store không nhận dấu gạch ngang trong Product ID
    return f"voicecash_{plan_code.replace('-', '_')}_{cycle}"


def demo_payment_enabled() -> bool:
    env = (settings.ENVIRONMENT or settings.APP_ENV or "").strip().lower()
    return settings.DEMO_PAYMENT_ENABLED and env not in ("production", "prod")


def _current(cfg: ai.UserAIConfig, plans: Dict[str, Dict[str, Any]], db: Session) -> Dict[str, Any]:
    plan = plans.get(cfg.plan_code) if cfg.plan_code else None
    effective = cfg.effective_intents()
    if plan:
        name = plan["name"]
    elif cfg.is_trial:
        name = "Dùng thử"
    elif cfg.plan_code:
        name = ai.LEGACY_PLAN_NAMES.get(cfg.plan_code, cfg.plan_code)
    else:
        name = "Mặc định (Toàn diện)" if cfg.is_unrestricted else "Tùy chỉnh"
    return {
        "plan_code": cfg.plan_code,
        "plan_name": name,
        "is_trial": cfg.is_trial,
        "is_unrestricted": cfg.is_unrestricted,
        "is_ai_locked": cfg.is_ai_locked,
        "intent_count": len(effective),
        "effective_intents": effective,
        "allow_multi_item": cfg.allow_multi_item,
        "allow_ocr": cfg.allow_ocr,
        "daily_limit": ai.plan_daily_limit(cfg, plans),
        "usage_today": get_usage(cfg, db).to_dict(),
        "subscribed_at": cfg.subscribed_at.isoformat() if cfg.subscribed_at else None,
        "expires_at": cfg.expires_at.isoformat() if cfg.expires_at else None,
        "days_remaining": cfg.days_remaining,
        "subscription_status": cfg.subscription_status,
    }


@router.get("/agent/plans", dependencies=[Depends(require_permission("voice:use"))])
def list_plans(user_id: int = Depends(get_current_user_id), db: Session = Depends(get_db)):
    plans = ai.get_plans(db)
    cfg = ai.get_user_ai_config(user_id, db=db)
    items = []
    for plan in sorted(plans.values(), key=lambda p: (int(p.get("price_vnd") or 0), p["code"])):
        if plan["code"] == "locked":
            continue
        allowed = plan.get("allowed_intents")
        codes = list(ai.INTENT_ORDER) if allowed is None else list(allowed)
        items.append({
            "code": plan["code"],
            "name": plan["name"],
            "price_vnd": int(plan.get("price_vnd") or 0),
            "description": plan.get("description") or "",
            "allowed_intents": allowed,
            "intent_count": len(codes),
            "intent_labels": [ai.INTENT_LABELS.get(c, c) for c in codes],
            "allow_multi_item": bool(plan.get("allow_multi_item")),
            "allow_ocr": bool(plan.get("allow_ocr")),
            "daily_limit": plan.get("daily_limit"),
            "product_ids": {cycle: store_product_id(plan["code"], cycle) for cycle in DURATION_DAYS},
            # Gói đã hết hạn thì cho mua lại
            "is_current": cfg.plan_code == plan["code"] and cfg.subscription_status != "EXPIRED",
        })
    return {
        "success": True,
        "data": {
            "current": _current(cfg, plans, db),
            "plans": items,
            "demo_payment_enabled": demo_payment_enabled(),
        },
    }


@router.post("/agent/plans/subscribe")
def subscribe_demo(
    body: DemoSubscribeRequest,
    user_id: int = Depends(require_store_owner),
    db: Session = Depends(get_db),
):
    """Thanh toán mô phỏng: mở gói ngay, giá và thời hạn do BE quyết định."""
    if not demo_payment_enabled():
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Thanh toán mô phỏng đang tắt trên máy chủ này")

    code = body.plan_code.strip().lower()
    plans = ai.get_plans(db)
    if code == "locked" or code not in plans:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Không tìm thấy gói dịch vụ")

    plan = plans[code]
    base_price = int(plan.get("price_vnd") or 0)
    amount = base_price * PRICE_MONTHS[body.billing_cycle]
    days = DURATION_DAYS[body.billing_cycle]
    order_id = f"DEMO-{datetime.now():%y%m%d}-{uuid4().hex[:8].upper()}"
    before = ai.get_user_ai_config(user_id, db=db)
    renewing = before.plan_code == code and before.subscription_status != "EXPIRED"

    updated = ai.set_user_ai_feature(
        db=db,
        user_id=user_id,
        plan_code=code,
        note=f"Thanh toán mô phỏng (không thu tiền) | {order_id}",
        admin_id=user_id,
        duration_days=days,
        extend=True,  # mua lại gói còn hạn thì cộng tiếp, không mất ngày đã trả
    )
    if not updated:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Không tìm thấy tài khoản")

    log_event(
        level="INFO",
        step="OTHER",
        message=f"[DEMO] Đăng ký gói AI '{plan['name']}' ({code}), không thu tiền",
        detail={
            "plan_code": code,
            "billing_cycle": body.billing_cycle,
            "duration_days": days,
            "payment_provider": body.payment_provider,
            "product_id": store_product_id(code, body.billing_cycle),
            "order_id": order_id,
            "price_vnd": base_price,
            "amount_vnd": amount,
            "is_demo": True,
        },
        user_id=user_id,
        status_code=200,
        api_path="/api/v2/agent/plans/subscribe",
    )
    return {
        "success": True,
        "message": f"Đã {'gia hạn' if renewing else 'mở'} {plan['name']} (thanh toán mô phỏng, không trừ tiền)",
        "data": {
            "order_id": order_id,
            "amount_vnd": amount,
            "is_demo": True,
            "current": _current(ai.get_user_ai_config(user_id, db=db), plans, db),
        },
    }
