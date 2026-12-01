# app/routes/groq_route.py

import os
import asyncio
import logging
import tempfile
import traceback

from typing import Any, Optional
import re
from app.services.closing.closing_guard import PERIOD_CLOSED_CODE, is_period_closed_message
from fastapi import (
    APIRouter,
    UploadFile,
    File,
    Depends,
    HTTPException,
    Query,
    status,
)

from app.configs.permissions import INTENT_PERMISSIONS
from app.services.permission_service import PermissionService
from app.ai.llm.groq_service import GroqService
from app.ai.core.agent import Agent as TransactionAgent

from app.schemas.analysis_schema import AnalysisRequest, FormDraftRequest
from app.ai.core.form_draft import FORM_INTENTS, build_entities, describe
from app.configs.jwt import get_current_user_id, require_permission

from app.ai.rag.normalization_service import NormalizationService
from app.services.session_store_service import SessionStoreService
from app.configs.database import get_db
from sqlalchemy.orm import Session


router = APIRouter()
logger = logging.getLogger(__name__)


# ============================================================
# SERVICES
# ============================================================

groq_service = GroqService()

# Chuẩn hóa từ lóng / đơn vị / tiền tệ bằng regex + từ điển (không cần vector DB)
normalization_service = NormalizationService()


# ============================================================
# AGENT
# ============================================================

transaction_agent = TransactionAgent(
    llm=groq_service,
    rag=normalization_service
)


# ============================================================
# TRANSACTION - AGENT
# ============================================================

from pydantic import BaseModel, Field


class SubscribePlanRequest(BaseModel):
    plan_code: str = Field(..., min_length=1, max_length=64, description="Mã gói AI muốn đăng ký (vd: basic_50k, standard, pro)")
    billing_cycle: Optional[str] = Field("monthly", description="Chu kỳ thanh toán: monthly (30 ngày) hoặc yearly (365 ngày)")
    payment_provider: Optional[str] = Field("google_play", description="Cổng thanh toán: google_play")
    google_play_product_id: Optional[str] = Field(None, max_length=128, description="Mã SKU subscription trên Google Play Console")
    purchase_token: Optional[str] = Field(None, max_length=512, description="Purchase token từ Google Play BillingClient")
    order_id: Optional[str] = Field(None, max_length=128, description="Mã đơn hàng Google Play (GPA.xxxx-...)")


@router.get("/agent/features", dependencies=[Depends(require_permission("voice:use"))])
def get_my_ai_features(
    current_user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    """
    Trả về gói AI và danh sách intent / tính năng (multi-item, OCR) đang mở cho tài khoản hiện tại.
    Mobile / Web dùng để hiển thị gói đang dùng và ẩn/khóa các chức năng chưa mở.
    """
    from app.services.ai_feature_service import INTENT_LABELS, get_plans, get_user_ai_config

    cfg = get_user_ai_config(current_user_id, db=db)
    plans = get_plans(db)
    plan_info = plans.get(cfg.plan_code) if cfg.plan_code else None
    effective = cfg.effective_intents()
    return {
        "success": True,
        "data": {
            "user_id": current_user_id,
            "plan_code": cfg.plan_code,
            "plan_name": plan_info["name"] if plan_info else ("Mặc định (Toàn diện)" if cfg.is_unrestricted else "Tùy chỉnh"),
            "is_unrestricted": cfg.is_unrestricted,
            "is_ai_locked": cfg.is_ai_locked,
            "allowed_intents": list(cfg.allowed_intents) if cfg.allowed_intents is not None else None,
            "effective_intents": effective,
            "effective_intent_labels": [INTENT_LABELS.get(c, c) for c in effective],
            "intent_count": len(effective),
            "allow_multi_item": cfg.allow_multi_item,
            "allow_ocr": cfg.allow_ocr,
            "subscribed_at": cfg.subscribed_at.isoformat() if cfg.subscribed_at else None,
            "expires_at": cfg.expires_at.isoformat() if cfg.expires_at else None,
            "days_remaining": cfg.days_remaining,
            "subscription_status": cfg.subscription_status,
        },
    }


@router.get("/agent/plans", dependencies=[Depends(require_permission("voice:use"))])
def list_available_ai_plans(
    current_user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    """
    Danh sách các gói dịch vụ AI đang mở bán cho người dùng trên Mobile xem & đăng ký,
    kèm thông tin gói hiện tại của tài khoản.
    """
    from app.services.ai_feature_service import INTENT_LABELS, INTENT_ORDER, get_plans, get_user_ai_config

    plans_map = get_plans(db)
    cfg = get_user_ai_config(current_user_id, db=db)

    subscribable = []
    for plan in sorted(plans_map.values(), key=lambda p: (int(p.get("price_vnd") or 0), p["code"])):
        if plan["code"] == "locked":
            continue
        allowed = plan.get("allowed_intents")
        effective_codes = list(INTENT_ORDER) if allowed is None else list(allowed)
        subscribable.append({
            "code": plan["code"],
            "name": plan["name"],
            "price_vnd": int(plan.get("price_vnd") or 0),
            "description": plan.get("description") or "",
            "allowed_intents": allowed,
            "intent_count": len(effective_codes),
            "intent_labels": [INTENT_LABELS.get(c, c) for c in effective_codes],
            "allow_multi_item": bool(plan.get("allow_multi_item", True)),
            "allow_ocr": bool(plan.get("allow_ocr", True)),
            "is_current": cfg.plan_code == plan["code"],
        })

    current_effective = cfg.effective_intents()
    current_plan_info = plans_map.get(cfg.plan_code) if cfg.plan_code else None
    return {
        "success": True,
        "data": {
            "current": {
                "plan_code": cfg.plan_code,
                "plan_name": current_plan_info["name"] if current_plan_info else ("Mặc định (Toàn diện)" if cfg.is_unrestricted else "Tùy chỉnh"),
                "is_unrestricted": cfg.is_unrestricted,
                "is_ai_locked": cfg.is_ai_locked,
                "intent_count": len(current_effective),
                "effective_intents": current_effective,
                "allow_multi_item": cfg.allow_multi_item,
                "allow_ocr": cfg.allow_ocr,
                "subscribed_at": cfg.subscribed_at.isoformat() if cfg.subscribed_at else None,
                "expires_at": cfg.expires_at.isoformat() if cfg.expires_at else None,
                "days_remaining": cfg.days_remaining,
                "subscription_status": cfg.subscription_status,
            },
            "plans": subscribable,
        },
    }


@router.post("/agent/plans/subscribe", dependencies=[Depends(require_permission("voice:use"))])
def subscribe_ai_plan(
    body: SubscribePlanRequest,
    current_user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db),
):
    """
    Người dùng tự đăng ký / chuyển đổi gói AI trên ứng dụng Mobile.
    Có hiệu lực ngay lập tức (xóa cache RAM và áp dụng prompt rút gọn tương ứng).
    """
    from app.services import ai_feature_service
    from app.services.system_log_service import log_event

    code = body.plan_code.strip().lower()
    if code == "locked":
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="Không thể đăng ký gói khóa AI",
        )

    plans_map = ai_feature_service.get_plans(db)
    if code not in plans_map:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Không tìm thấy gói dịch vụ '{code}'",
        )

    plan = plans_map[code]
    cycle = (body.billing_cycle or "monthly").strip().lower()
    duration_days = 365 if cycle == "yearly" else 30
    provider = (body.payment_provider or "google_play").strip().lower()
    note_parts = [f"Đăng ký gói {plan['name']} ({'1 năm' if duration_days == 365 else '1 tháng'}) qua {provider}"]
    if body.order_id:
        note_parts.append(f"Order: {body.order_id}")

    updated = ai_feature_service.set_user_ai_feature(
        db=db,
        user_id=current_user_id,
        plan_code=code,
        note=" | ".join(note_parts),
        admin_id=current_user_id,
        duration_days=duration_days,
        send_confirmation_email=True,
    )
    if not updated:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Không tìm thấy tài khoản")

    log_event(
        level="INFO",
        step="OTHER",
        message=f"Người dùng đăng ký gói AI '{plan['name']}' ({code}) qua {provider}",
        detail={
            "plan_code": code,
            "billing_cycle": cycle,
            "duration_days": duration_days,
            "payment_provider": provider,
            "google_play_product_id": body.google_play_product_id,
            "order_id": body.order_id,
            "has_purchase_token": bool(body.purchase_token),
            "price_vnd": plan.get("price_vnd", 0),
            "expires_at": updated.get("expires_at"),
        },
        user_id=current_user_id,
        status_code=200,
        api_path="/api/v1/agent/plans/subscribe",
    )

    return {
        "success": True,
        "message": f"Đã kích hoạt {plan['name']} thành công! Email xác nhận đã được gửi tới hộp thư của bạn.",
        "data": {
            "plan_code": updated["plan_code"],
            "plan_name": plan["name"],
            "intent_count": updated["intent_count"],
            "effective_intents": updated["effective_intents"],
            "allow_multi_item": updated["allow_multi_item"],
            "allow_ocr": updated["allow_ocr"],
            "subscribed_at": updated.get("subscribed_at"),
            "expires_at": updated.get("expires_at"),
            "days_remaining": updated.get("days_remaining"),
            "subscription_status": updated.get("subscription_status"),
        },
    }


@router.post("/agent/messages", dependencies=[Depends(require_permission("voice:use"))])
async def voice_transaction(
    request: AnalysisRequest,
    current_user_id: int = Depends(
        get_current_user_id
    )
):

    try:
        prev_voice_ctx = (
            SessionStoreService.get_confirmation(f"voice_ctx:{current_user_id}")
            if not request.voice_id
            else None
        )

        result = await transaction_agent.run(
            user_id=current_user_id,
            text=request.text
        )

        req_method = getattr(request, "input_method", None)
        is_voice = bool(request.voice_id or (req_method and req_method.upper() == "VOICE"))
        input_method_val = "VOICE" if is_voice else "MANUAL"

        if request.voice_id:
            def _sync_update_vr():
                try:
                    from app.models.voice_record_model import VoiceRecord
                    from app.configs.database import SessionLocal
                    with SessionLocal() as db_session:
                        v_rec = db_session.query(VoiceRecord).filter(VoiceRecord.voice_id == request.voice_id).first()
                        if v_rec:
                            v_rec.intent = result.get("intent")
                            # Cộng dồn token với lần phân tích ở bước STT trước đó (cùng giao dịch)
                            from app.ai.token_usage import merge_usage
                            v_rec.llm_output = merge_usage(v_rec.llm_output, result.get("analysis"))
                            if not v_rec.user_id:
                                v_rec.user_id = current_user_id
                            mcp_res = result.get("mcp_result") if isinstance(result, dict) else None
                            if not result.get("success") or (
                                isinstance(mcp_res, dict)
                                and (mcp_res.get("success") is False or mcp_res.get("status") in ("error", "need_information"))
                            ):
                                v_rec.status = "FAILED"
                                err_msg = (mcp_res.get("message") if isinstance(mcp_res, dict) else None) or result.get("message")
                                if err_msg:
                                    v_rec.error_message = str(err_msg)
                            elif (
                                isinstance(mcp_res, dict)
                                and mcp_res.get("status") != "waiting_confirmation"
                                and mcp_res.get("success") is True
                            ):
                                v_rec.status = "SUCCESS"
                            db_session.commit()
                except Exception as ex:
                    logger.warning(f"Lỗi cập nhật VoiceRecord analysis: {ex}")

            await asyncio.to_thread(_sync_update_vr)

        # Ghi SystemLog (step=LLM) đo token & độ trễ của mỗi giao dịch AI (chạy nền, không làm chậm response)
        analysis_data = result.get("analysis") if isinstance(result, dict) else None
        tok_usage = analysis_data.get("token_usage") if isinstance(analysis_data, dict) else None
        if isinstance(tok_usage, dict):
            def _log_llm_token_usage():
                try:
                    from app.services.system_log_service import log_event
                    from app.services.ai_feature_service import get_user_ai_config
                    cfg = get_user_ai_config(current_user_id)
                    calls = tok_usage.get("calls") or []
                    last_call = calls[-1] if calls and isinstance(calls[-1], dict) else {}
                    in_tok = tok_usage.get("input_tokens")
                    out_tok = tok_usage.get("output_tokens")
                    tot_tok = tok_usage.get("total_tokens")
                    lat_ms = last_call.get("latency_ms")
                    intent_name = result.get("intent") or analysis_data.get("intent") or "unknown"
                    log_event(
                        level="INFO",
                        step="LLM",
                        message=(
                            f"AI [{intent_name}] — {tot_tok if tot_tok is not None else '?'} tokens "
                            f"(in: {in_tok}, out: {out_tok})"
                        ),
                        detail={
                            "intent": intent_name,
                            "model": analysis_data.get("model") or last_call.get("model"),
                            "provider": analysis_data.get("provider"),
                            "prompt_version": analysis_data.get("prompt_version"),
                            "plan_code": cfg.plan_code,
                            "prompt_pruned": not cfg.is_unrestricted or not cfg.allow_multi_item,
                            "input_tokens": in_tok,
                            "output_tokens": out_tok,
                            "total_tokens": tot_tok,
                            "llm_calls": tok_usage.get("llm_calls", 1),
                            "token_usage": tok_usage,
                            "voice_id": request.voice_id,
                            "input_method": input_method_val,
                        },
                        user_id=current_user_id,
                        status_code=200,
                        api_path="/api/v1/agent/messages",
                        duration_ms=float(lat_ms) if lat_ms is not None else None,
                    )
                except Exception as ex:
                    logger.debug(f"Không ghi được SystemLog token LLM: {ex}")

            await asyncio.to_thread(_log_llm_token_usage)

        mcp_res_top = result.get("mcp_result") if isinstance(result, dict) else None
        is_ai_failed = bool(
            not result.get("success")
            or (
                isinstance(mcp_res_top, dict)
                and (mcp_res_top.get("success") is False or mcp_res_top.get("status") in ("error", "need_information"))
            )
        )

        if request.voice_id:
            SessionStoreService.save_confirmation(
                session_key=f"voice_ctx:{current_user_id}",
                data={
                    "voice_id": request.voice_id,
                    "ai_intent": result.get("intent"),
                    "ai_entities": ((result.get("analysis") or {}).get("entities") if isinstance(result.get("analysis"), dict) else None) or {},
                    "ai_payload": mcp_res_top.get("payload") if isinstance(mcp_res_top, dict) else None,
                    "failed": is_ai_failed,
                },
                user_id=current_user_id,
                ttl_seconds=300,
            )
            SessionStoreService.update_confirmation(
                current_user_id,
                {
                    "voice_id": request.voice_id,
                    "input_method": "VOICE",
                },
            )
        elif prev_voice_ctx and prev_voice_ctx.get("voice_id") and prev_voice_ctx.get("failed"):
            SessionStoreService.update_confirmation(
                current_user_id,
                {
                    "voice_id": prev_voice_ctx["voice_id"],
                    "input_method": "VOICE",
                    "original_ai_snapshot": prev_voice_ctx,
                },
            )
        else:
            SessionStoreService.update_confirmation(
                current_user_id,
                {
                    "voice_id": None,
                    "input_method": input_method_val,
                },
            )

        return result

    except Exception as e:
        from app.ai.llm.groq_client_pool import get_groq_pool, is_rate_limit_error

        if is_rate_limit_error(e):
            # Tất cả API key Groq đều hết hạn mức: không cần in traceback, báo người dùng thử lại sau
            wait_min = max(1, round(get_groq_pool().seconds_until_available() / 60))
            logger.error(f"Tất cả Groq API key đều hết hạn mức, dùng lại được sau ~{wait_min} phút: {e}")
            return {
                "success": False,
                "status": "rate_limited",
                "message": f"Hệ thống AI đang hết lượt xử lý, vui lòng thử lại sau khoảng {wait_min} phút.",
                "retry_after_minutes": wait_min,
            }

        logger.error(f"Lỗi xử lý giao dịch giọng nói: {e}", exc_info=True)

        # Chi tiết lỗi đã được log; không trả exception nội bộ (SQL, stacktrace...) ra client
        return {
            "success": False,
            "message": "Lỗi xử lý giao dịch"
        }


from app.controllers.product_controller import ProductController
from app.configs.database import get_db
# pyrefly: ignore [missing-import]
from sqlalchemy.orm import Session
from app.ai.mcp.client import (
    call_mcp_tool,
    normalize_mcp_result
)
from app.schemas.agent_schema import AgentConfirmRequest
from app.services.agent_confirm_service import AgentConfirmService
from app.services.data_lake_service import DataLakeService
import copy


def _attach_error_message(result: Any) -> None:
    """
    Lỗi từ MCP trả về dạng {"success": False, "error": "Error executing tool x: 409: ..."}
    → luôn có `message` dễ đọc cho app; kỳ đã chốt → thêm `code` = PERIOD_CLOSED để app hỏi người dùng.
    """
    if not isinstance(result, dict):
        return
    raw = result.get("message") or result.get("error") or result.get("detail")
    if isinstance(raw, list):
        raw = " ".join(getattr(x, "text", str(x)) for x in raw)
    msg = re.sub(r"^\s*Error executing tool [\w_]+:\s*", "", str(raw or "")).strip()
    msg = re.sub(r"^\d{3}:\s*", "", msg).strip()
    result["message"] = msg or "Không thể lưu giao dịch. Vui lòng thử lại."
    if is_period_closed_message(msg):
        result["code"] = PERIOD_CLOSED_CODE


def _debt_input_text(payload: dict) -> Optional[str]:
    """
    Nội dung lưu vào Transaction.input_text của giao dịch ghi nợ:
    câu gốc người dùng nhập/nói (đầu vào NLP), kèm ghi chú nếu có (vd: ghi bổ sung kỳ đã chốt).
    """
    parts = [str(payload.get(k)).strip() for k in ("input_text", "note") if payload.get(k)]
    return " — ".join(dict.fromkeys(p for p in parts if p)) or None


def _resolve_account_id(db: Session, user_id: int, payload: dict) -> int:
    """
    Tài khoản nhận/chi tiền cho thu nợ / trả nợ khi xác nhận giao dịch giọng nói.
    Dùng account_id trong payload nếu có (service công nợ sẽ kiểm tra tài khoản thuộc đúng user);
    nếu không có thì lấy tài khoản mặc định CỦA CHÍNH USER (ưu tiên tiền mặt, chưa có thì tạo).
    Trước đây mặc định là account_id = 1 — tài khoản của một user khác.
    """
    if payload.get("account_id"):
        return int(payload["account_id"])
    from app.services.account_service import AccountService

    account = AccountService.get_default_account(db=db, user_id=user_id) or AccountService.get_or_create_account_by_name(
        db=db, user_id=user_id, account_name="Tiền mặt", account_type="CASH"
    )
    return account.account_id


def _compute_snapshot_diff(
    orig_snap: dict,
    final_intent: str,
    final_payload: dict,
) -> tuple[dict, str]:
    """So sánh kết quả AI ban đầu (trước khi mở biểu mẫu / gõ lại) với bản người dùng xác nhận cuối cùng."""
    diff_ai: dict[str, Any] = {}
    diff_corr: dict[str, Any] = {}

    ai_intent = orig_snap.get("ai_intent")
    if ai_intent and final_intent and str(ai_intent).strip().lower() != str(final_intent).strip().lower():
        diff_ai["intent"] = ai_intent
        diff_corr["intent"] = final_intent

    ai_payload = orig_snap.get("ai_payload") if isinstance(orig_snap.get("ai_payload"), dict) else {}
    ai_entities = orig_snap.get("ai_entities") if isinstance(orig_snap.get("ai_entities"), dict) else {}

    def _empty(v: Any) -> bool:
        return v is None or (isinstance(v, str) and not v.strip())

    def _ai_val(p_key: str, e_key: str) -> Any:
        if p_key in ai_payload and ai_payload[p_key] is not None:
            return ai_payload[p_key]
        return ai_entities.get(e_key)

    field_pairs = [
        ("product_name", "product", "product"),
        ("quantity", "quantity", "quantity"),
        ("unit_price", "price", "price"),
        ("unit", "unit", "unit"),
        ("customer_name", "customer", "customer"),
        ("supplier_name", "supplier", "supplier"),
        ("payment_status", "payment", "payment"),
        ("category_name", "category", "category"),
        ("amount", "price", "amount"),
    ]
    for p_key, e_key, label in field_pairs:
        ov = _ai_val(p_key, e_key)
        nv = final_payload.get(p_key)
        if p_key == "amount" and nv is None:
            continue
        if p_key == "unit_price" and final_intent in ("chi_phi", "chi_tien", "thu_no_khach", "tra_no_nha_cung_cap", "khach_ghi_no", "ghi_no_nha_cung_cap") and nv in (None, 0, 0.0):
            continue
        if _empty(ov) and _empty(nv):
            continue
        if _empty(ov) != _empty(nv):
            if nv in (0, 0.0) and _empty(ov):
                continue
            diff_ai[label] = ov
            diff_corr[label] = nv
            continue
        try:
            if isinstance(ov, (int, float)) or isinstance(nv, (int, float)):
                if abs(float(ov) - float(nv)) > 1e-4:
                    diff_ai[label] = ov
                    diff_corr[label] = nv
                continue
        except (TypeError, ValueError):
            pass
        if str(ov).strip().lower() != str(nv).strip().lower():
            diff_ai[label] = ov
            diff_corr[label] = nv

    changed = list(diff_ai.keys())
    if not changed:
        ctype = "CONFIRM_WITHOUT_CHANGE"
    elif "intent" in changed and len(changed) == 1:
        ctype = "INTENT_CORRECTION"
    elif len(changed) == 1:
        ctype = "FIELD_CORRECTION"
    else:
        ctype = "MULTI_FIELD_CORRECTION"

    return {"ai": diff_ai, "correction": diff_corr}, ctype


@router.post("/agent/form-drafts", dependencies=[Depends(require_permission("voice:use"))])
async def form_draft(
    request: FormDraftRequest,
    current_user_id: int = Depends(get_current_user_id),
):
    """
    Nhập giao dịch bằng biểu mẫu (không gọi AI): cùng định dạng kết quả với /agent/messages,
    app đưa thẳng sang màn Xác nhận rồi /agent/pending-action/confirmation.
    Bảo toàn voice_id & snapshot AI nếu người dùng chuyển sang biểu mẫu để sửa lệnh giọng nói vừa nói.
    """
    if request.intent not in FORM_INTENTS:
        raise HTTPException(status_code=422, detail=f"Nghiệp vụ '{request.intent}' chưa hỗ trợ nhập bằng biểu mẫu")

    prev_pending = SessionStoreService.get_confirmation(current_user_id)
    prev_voice_ctx = SessionStoreService.get_confirmation(f"voice_ctx:{current_user_id}")
    inherited_vid = (
        request.voice_id
        or (prev_pending.get("voice_id") if isinstance(prev_pending, dict) else None)
        or (prev_voice_ctx.get("voice_id") if isinstance(prev_voice_ctx, dict) else None)
    )
    orig_snapshot = None
    if inherited_vid:
        if isinstance(prev_pending, dict) and prev_pending.get("original_ai_snapshot"):
            orig_snapshot = prev_pending["original_ai_snapshot"]
        elif isinstance(prev_pending, dict) and prev_pending.get("voice_id") == inherited_vid:
            orig_snapshot = {
                "voice_id": inherited_vid,
                "ai_intent": prev_pending.get("intent"),
                "ai_payload": prev_pending.get("payload"),
                "ai_entities": (prev_voice_ctx or {}).get("ai_entities") if isinstance(prev_voice_ctx, dict) else {},
            }
        elif isinstance(prev_voice_ctx, dict) and prev_voice_ctx.get("voice_id") == inherited_vid:
            orig_snapshot = prev_voice_ctx

    text = describe(request)
    result = await transaction_agent.run_structured(
        user_id=current_user_id,
        intent=request.intent,
        entities=build_entities(request),
        text=text,
    )
    if inherited_vid:
        SessionStoreService.update_confirmation(
            current_user_id,
            {
                "voice_id": inherited_vid,
                "input_method": "VOICE",
                "original_ai_snapshot": orig_snapshot,
            },
        )
    else:
        SessionStoreService.update_confirmation(current_user_id, {"voice_id": None, "input_method": "MANUAL"})
    return result


@router.post("/agent/pending-action/confirmation", dependencies=[Depends(require_permission("voice:use"))])
async def confirm_action(
    body: Optional[AgentConfirmRequest] = None,
    session_id: Optional[str] = Query(None),
    current_user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    # Phiên chờ xác nhận luôn được lưu theo user_id của người đang đăng nhập.
    # Không dùng session_id do client gửi lên để tránh truy cập phiên của user khác.
    requested_session = (body.session_id if body and body.session_id else None) or session_id
    if requested_session and str(requested_session).strip() != str(current_user_id):
        return {
            "success": False,
            "message": "Phiên xác nhận không hợp lệ"
        }
    session_key = current_user_id
    pending = SessionStoreService.get_confirmation(session_key)

    if not pending:
        return {
            "success": False,
            "message": "Không có thao tác nào đang chờ xác nhận"
        }

    intent = pending["intent"]

    # Kiểm tra gói AI của tài khoản (chặn nếu admin vừa hạ gói/tắt intent trước lúc bấm xác nhận)
    from app.services.ai_feature_service import get_user_ai_config, locked_intent_message
    ai_cfg = get_user_ai_config(current_user_id, db=db)
    if not ai_cfg.is_intent_allowed(intent):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=locked_intent_message(intent, ai_cfg.plan_code),
        )

    # Thao tác bằng giọng nói phải có cùng quyền như thao tác bằng tay
    required_permission = INTENT_PERMISSIONS.get(intent)
    if required_permission and not PermissionService.has_permission(current_user_id, required_permission):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Bạn không có quyền '{required_permission}' để xác nhận thao tác '{intent}'"
        )
    # Giao dịch kèm thêm sản phẩm mới vào danh mục cần thêm quyền tạo sản phẩm
    if (pending.get("payload") or {}).get("new_product") and not PermissionService.has_permission(current_user_id, "product:create"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn không có quyền 'product:create' để thêm sản phẩm mới vào danh mục"
        )

    # Giao dịch kèm tạo nhà cung cấp mới cần thêm quyền quản lý nhà cung cấp
    if (pending.get("payload") or {}).get("new_supplier") and not PermissionService.has_permission(current_user_id, "supplier:manage"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn không có quyền 'supplier:manage' để tạo nhà cung cấp mới"
        )
    # Giao dịch kèm tạo khách hàng mới cần thêm quyền quản lý khách hàng
    if (pending.get("payload") or {}).get("new_customer") and not PermissionService.has_permission(current_user_id, "customer:manage"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Bạn không có quyền 'customer:manage' để tạo khách hàng mới"
        )

    ai_result = copy.deepcopy(pending["payload"])
    payload = pending["payload"]
    correction_diff = None
    correction_type = "CONFIRM_WITHOUT_CHANGE"

    # ========================================================
    # XỬ LÝ BẢN HIỆU CHỈNH CỦA NGƯỜI DÙNG (NẾU CÓ)
    # ========================================================
    if body and body.corrected_transaction:
        payload, correction_diff, correction_type = AgentConfirmService.validate_and_prepare_payload(
            pending_payload=pending["payload"],
            intent=intent,
            corrected=body.corrected_transaction,
            user_id=current_user_id
        )

    orig_snap = pending.get("original_ai_snapshot") if isinstance(pending, dict) else None
    if isinstance(orig_snap, dict):
        snap_diff, snap_type = _compute_snapshot_diff(orig_snap, intent, payload)
        if snap_diff.get("ai") or snap_diff.get("correction"):
            if not (correction_diff and (correction_diff.get("ai") or correction_diff.get("correction"))):
                correction_diff = snap_diff
                correction_type = snap_type
            else:
                merged_ai = {**snap_diff["ai"], **correction_diff.get("ai", {})}
                merged_corr = {**snap_diff["correction"], **correction_diff.get("correction", {})}
                correction_diff = {"ai": merged_ai, "correction": merged_corr}
                correction_type = "MULTI_FIELD_CORRECTION" if len(merged_ai) > 1 else snap_type
            ai_result = orig_snap.get("ai_payload") or {
                "intent": orig_snap.get("ai_intent"),
                "entities": orig_snap.get("ai_entities") or {},
            }

    body_voice_id = getattr(body, "voice_id", None) if body else None
    body_input_method = getattr(body, "input_method", None) if body else None

    voice_id = body_voice_id or pending.get("voice_id")
    is_voice = bool(
        voice_id or 
        (body_input_method and body_input_method.upper() == "VOICE") or 
        pending.get("input_method") == "VOICE"
    )
    payload["input_method"] = "VOICE" if is_voice else "MANUAL"
    if voice_id:
        payload["voice_id"] = voice_id

    if intent == "them_san_pham":
        result = await asyncio.to_thread(ProductController.create_product, data=payload, user_id=current_user_id, db=db)
    elif intent == "sua_san_pham":
        result = await asyncio.to_thread(ProductController.update_product, product_id=payload["product_id"], data=payload["data"], user_id=current_user_id, db=db)
    elif intent == "xoa_san_pham":
        result = await asyncio.to_thread(ProductController.delete_product, product_id=payload["product_id"], user_id=current_user_id, db=db)
    elif intent == "ban_hang":
        # Kiểm tra lại giá sau khi người dùng có thể đã sửa
        sale_price = payload.get("unit_price")
        if sale_price is not None:
            try:
                sale_price = float(sale_price)
            except (TypeError, ValueError):
                sale_price = 0.0
            if sale_price <= 0:
                return {"success": False, "message": "Giá bán phải lớn hơn 0đ. Vui lòng nhập lại giá bán."}
        res = await call_mcp_tool("export_inventory", {"payload": payload, "user_id": current_user_id})
        result = normalize_mcp_result(res)
    elif intent in ("mua_hang", "nhap_hang"):
        # Kiểm tra lại sau khi người dùng có thể đã sửa số lượng / giá
        try:
            import_qty = float(payload.get("quantity") or 0)
        except (TypeError, ValueError):
            import_qty = 0.0
        if not payload.get("items") and import_qty <= 0:
            return {"success": False, "message": "Số lượng nhập phải lớn hơn 0. Vui lòng nhập lại số lượng."}
        import_price = payload.get("unit_price")
        if import_price is not None:
            try:
                import_price = float(import_price)
            except (TypeError, ValueError):
                import_price = 0.0
            if import_price <= 0:
                return {"success": False, "message": "Giá nhập phải lớn hơn 0đ. Vui lòng nhập lại giá nhập."}
        res = await call_mcp_tool("import_inventory", {"payload": payload, "user_id": current_user_id})
        result = normalize_mcp_result(res)
    elif intent == "nhap_kho":
        res = await call_mcp_tool("nhap_kho", {"payload": payload, "user_id": current_user_id})
        result = normalize_mcp_result(res)
    elif intent == "xuat_kho":
        res = await call_mcp_tool("xuat_kho", {"payload": payload, "user_id": current_user_id})
        result = normalize_mcp_result(res)
    elif intent == "hang_hong":
        res = await call_mcp_tool("report_damage", {"payload": payload, "user_id": current_user_id})
        result = normalize_mcp_result(res)
    elif intent == "kiem_kho":
        res = await call_mcp_tool("adjust_stock", {"payload": payload, "user_id": current_user_id})
        result = normalize_mcp_result(res)
    elif intent == "chot_so":
        res = await call_mcp_tool("close_period", {
            "payload": {"period_params": payload.get("period_params"), "note": payload.get("note")},
            "user_id": current_user_id
        })
        result = normalize_mcp_result(res)
    elif intent in ("ghi_no_khach_hang", "khach_ghi_no"):
        # Ưu tiên số tiền người dùng đã sửa (amount), không thì dùng số tiền bản nháp
        debt_amount = payload.get("amount") if payload.get("amount") is not None else payload.get("original_amount")
        try:
            debt_amount = float(debt_amount)
        except (TypeError, ValueError):
            debt_amount = 0.0
        if debt_amount <= 0:
            return {"success": False, "message": "Số tiền ghi nợ phải lớn hơn 0. Vui lòng nhập lại số tiền khách nợ."}
        res = await call_mcp_tool("ghi_no_khach_hang", {
            "input": {
                "customer_id": payload.get("customer_id"),
                "customer_name": payload.get("customer_name"),
                "new_customer": bool(payload.get("new_customer")),
                "original_amount": debt_amount,
                "transaction_id": payload.get("transaction_id"),
                "note": _debt_input_text(payload),
                "input_method": payload.get("input_method", "MANUAL"),
            },
            "user_id": current_user_id
        })
        result = normalize_mcp_result(res)
    elif intent in ("thu_no_khach_hang", "thu_no_khach"):
        input_data = {
            "account_id": await asyncio.to_thread(_resolve_account_id, db, current_user_id, payload),
            "amount": payload.get("amount") or payload.get("original_amount"),
            "input_method": payload.get("input_method", "MANUAL"),
        }
        if payload.get("debt_id"):
            input_data["debt_id"] = payload["debt_id"]
        elif payload.get("customer_id"):
            input_data["customer_id"] = payload["customer_id"]
        res = await call_mcp_tool("thu_no_khach_hang", {"input": input_data, "user_id": current_user_id})
        result = normalize_mcp_result(res)
    elif intent in ("ghi_no_nha_cung_cap", "ncc_ghi_no"):
        # Ưu tiên số tiền người dùng đã sửa (amount), không thì dùng số tiền bản nháp
        supplier_debt_amount = payload.get("amount") if payload.get("amount") is not None else payload.get("original_amount")
        try:
            supplier_debt_amount = float(supplier_debt_amount)
        except (TypeError, ValueError):
            supplier_debt_amount = 0.0
        if supplier_debt_amount <= 0:
            return {"success": False, "message": "Số tiền ghi nợ phải lớn hơn 0. Vui lòng nhập lại số tiền nợ nhà cung cấp."}
        res = await call_mcp_tool("ghi_no_nha_cung_cap", {
            "input": {
                "supplier_id": payload.get("supplier_id"),
                "supplier_name": payload.get("supplier_name"),
                "new_supplier": bool(payload.get("new_supplier")),
                "original_amount": supplier_debt_amount,
                "transaction_id": payload.get("transaction_id"),
                "note": _debt_input_text(payload),
                "input_method": payload.get("input_method", "MANUAL"),
            },
            "user_id": current_user_id
        })
        result = normalize_mcp_result(res)
    elif intent in ("tra_no_nha_cung_cap", "tra_no_ncc"):
        input_data = {
            "account_id": await asyncio.to_thread(_resolve_account_id, db, current_user_id, payload),
            "amount": payload.get("amount") or payload.get("original_amount"),
            "note": payload.get("note"),
            "input_method": payload.get("input_method", "MANUAL"),
        }
        if payload.get("debt_id"):
            input_data["debt_id"] = payload["debt_id"]
        elif payload.get("supplier_id"):
            input_data["supplier_id"] = payload["supplier_id"]
        res = await call_mcp_tool("thu_no_nha_cung_cap", {"input": input_data, "user_id": current_user_id})
        result = normalize_mcp_result(res)
    elif intent in ("chi_phi", "chi_tien"):
        res = await call_mcp_tool("create_expense", {"payload": payload, "user_id": current_user_id})
        result = normalize_mcp_result(res)
    else:
        return {"success": False, "message": f"Chưa hỗ trợ xác nhận intent: {intent}"}

    # Nếu thực thi thất bại, không xóa session để user có thể sửa lại
    is_success = True
    if isinstance(result, dict):
        if result.get("success") is False or result.get("status") == "error":
            is_success = False

    if not is_success:
        _attach_error_message(result)
        if voice_id:
            try:
                from app.services.voice_record_service import mark_voice_record_rejected
                await asyncio.to_thread(
                    mark_voice_record_rejected,
                    db=db,
                    voice_id=voice_id,
                    user_id=current_user_id,
                    reason=result.get("message") if isinstance(result, dict) else "Xác nhận giao dịch không thành công"
                )
            except Exception as ex:
                logger.warning(f"Lỗi đánh dấu voice record rejected: {ex}")
        return result

    # Tool công nợ (ghi nợ / thu nợ / trả nợ) trả về dữ liệu không có `success`
    # → app coi là lỗi dù đã lưu DB. Luôn gắn success cho kết quả thành công.
    if isinstance(result, dict):
        result.setdefault("success", True)
        result.setdefault("message", "Đã lưu giao dịch thành công")
    elif result is not None:
        result = {"success": True, "message": "Đã lưu giao dịch thành công", "data": result}

    # ========================================================
    # LIÊN KẾT VOICE RECORD VỚI TRANSACTION & GHI DATA LAKE (CHẠY TRÊN THREADPOOL)
    # ========================================================
    tx_id = None
    if isinstance(result, dict):
        tx_id = result.get("transaction_id") or result.get("data", {}).get("transaction_id")

    def _sync_post_confirm():
        # 1. Ghi nhận User Correction Feedback TRƯỚC để DataLakeService.ingest_record đọc được ngay
        if correction_diff and (correction_diff.get("ai") or correction_diff.get("correction")):
            try:
                from app.services.user_correction_service import UserCorrectionService
                UserCorrectionService.save_user_correction(
                    db=db,
                    voice_record_id=voice_id,
                    transaction_id=tx_id,
                    user_id=current_user_id,
                    ai_result=ai_result,
                    corrected_result=payload,
                    diff=correction_diff,
                    correction_type=correction_type,
                )
            except Exception as uce:
                logger.warning(f"Lỗi lưu UserCorrection DB: {uce}")

            try:
                DataLakeService.save_correction_feedback(
                    voice_record_id=voice_id,
                    ai_result=ai_result,
                    final_transaction=payload,
                    diff=correction_diff,
                    correction_type=correction_type,
                    transaction_id=tx_id,
                    user_id=current_user_id
                )
            except Exception as dle:
                logger.warning(f"Lỗi lưu Data Lake correction: {dle}")

        # 2. Liên kết VoiceRecord với Transaction & ingest sang Data Lake (Tầng 3 + Tầng 4)
        if voice_id:
            try:
                from app.services.voice_record_service import link_voice_record_to_transaction
                link_voice_record_to_transaction(
                    db=db,
                    voice_id=voice_id,
                    transaction_id=tx_id,
                    user_id=current_user_id,
                    status="SUCCESS",
                    final_intent=intent,
                )
            except Exception as e:
                logger.warning(f"Lỗi liên kết voice record: {e}")

        try:
            from app.services.websocket_manager import trigger_report_update
            trigger_report_update(
                user_id=current_user_id,
                affected=["sales", "purchase", "expense", "debt", "inventory", "profit"]
            )
        except Exception as wse:
            logger.warning(f"Lỗi trigger ws update: {wse}")

    await asyncio.to_thread(_sync_post_confirm)

    SessionStoreService.delete_confirmation(session_key)
    SessionStoreService.delete_confirmation(f"voice_ctx:{current_user_id}")

    return result


@router.delete("/agent/pending-action", dependencies=[Depends(require_permission("voice:use"))])
async def cancel_action(
    session_id: Optional[str] = Query(None),
    current_user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    """
    Xử lý khi người dùng KHÔNG ĐỒNG Ý hoặc BẤM HỦY giao dịch.
    Cập nhật VoiceRecord trong DB và Data Lake sang trạng thái FAILED (không thành công).
    """
    # Chỉ được hủy phiên của chính mình (session_id khác user hiện tại bị bỏ qua)
    if session_id and str(session_id).strip() != str(current_user_id):
        return {
            "success": False,
            "message": "Phiên xác nhận không hợp lệ"
        }
    pending = SessionStoreService.pop_confirmation(current_user_id)
    prev_ctx = SessionStoreService.pop_confirmation(f"voice_ctx:{current_user_id}")
    cancel_vid = (pending.get("voice_id") if isinstance(pending, dict) else None) or (
        prev_ctx.get("voice_id") if isinstance(prev_ctx, dict) else None
    )

    if cancel_vid:
        try:
            from app.services.voice_record_service import mark_voice_record_rejected
            await asyncio.to_thread(
                mark_voice_record_rejected,
                db=db,
                voice_id=cancel_vid,
                user_id=current_user_id,
                reason="Người dùng đã hủy bỏ / không đồng ý xác nhận giao dịch"
            )
        except Exception as e:
            logger.warning(f"Lỗi cập nhật trạng thái hủy bỏ voice record: {e}")

    return {
        "success": True,
        "status": "cancelled",
        "message": "Đã hủy thao tác giao dịch thành công"
    }


confirm_agent_endpoint = confirm_action
