# app/routes/groq_route.py

import os
import time
import asyncio
import logging
import tempfile
import traceback

from typing import Any, Optional
import re
from app.services.voice_record_service import apply_agent_result
from app.services.closing.closing_guard import PERIOD_CLOSED_CODE, is_period_closed_message
from fastapi import (
    APIRouter,
    BackgroundTasks,
    UploadFile,
    File,
    Depends,
    HTTPException,
    Query,
    status,
)

from app.configs.permissions import INTENT_PERMISSIONS
from app.services.permission_service import PermissionService
from app.services.groq_service import groq_service
from app.services.ai_usage_service import count_one, save_one
from app.ai.core.agent import Agent as TransactionAgent
from app.ai.core.form_draft import FORM_INTENTS, build_entities, describe

from app.schemas.analysis_schema import AnalysisRequest, FormDraftRequest
from app.configs.jwt import get_current_user_id, require_permission

from app.ai.rag.normalization_service import NormalizationService
from app.services.session_store_service import SessionStoreService


router = APIRouter()
logger = logging.getLogger(__name__)


# ============================================================
# SERVICES
# ============================================================

# Dùng chung singleton groq_service với STT để tránh khởi tạo trùng lặp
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

_CAPTURE_MODE_PERMISSIONS = {
    "voice": ("voice:use", "Bạn không có quyền sử dụng trợ lý giọng nói"),
    "manual": ("manual:use", "Bạn không có quyền sử dụng chức năng Gõ câu nhập tay"),
    "form": ("form:use", "Bạn không có quyền sử dụng chức năng Chọn nhanh"),
}


def _ensure_capture_access(user_id: int, *, mode: str = "any") -> None:
    """
    Phân tách độc lập 3 quyền ghi giao dịch:
    - mode="voice": yêu cầu `voice:use`
    - mode="manual": yêu cầu `manual:use`
    - mode="form": yêu cầu `form:use`
    - mode="any" (xác nhận / hủy): chỉ cần có ít nhất 1 trong 3 quyền trên
      (khi xác nhận lưu, `confirm_action` vẫn kiểm tra quyền chi tiết theo INTENT_PERMISSIONS).
    """
    from app.services.permission_service import PermissionService

    access = PermissionService.get_user_access(user_id)
    if not access.exists:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Tài khoản không tồn tại hoặc đã hết phiên")
    if access.is_locked:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Tài khoản đã bị tạm khóa")
    if mode in _CAPTURE_MODE_PERMISSIONS:
        perm_code, msg = _CAPTURE_MODE_PERMISSIONS[mode]
        if not access.has(perm_code):
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=msg)
        return
    if any(access.has(code) for code in ("voice:use", "manual:use", "form:use")):
        return
    raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Bạn không có quyền ghi nhận giao dịch")


@router.post("/agent/messages")
async def voice_transaction(
    request: AnalysisRequest,
    current_user_id: int = Depends(
        get_current_user_id
    ),
    background_tasks: BackgroundTasks = None,
):
    route_start = time.perf_counter()
    req_method = getattr(request, "input_method", None)
    is_voice = bool(request.voice_id or (req_method and req_method.upper() == "VOICE"))
    _ensure_capture_access(current_user_id, mode="voice" if is_voice else "manual")

    # Nếu user đang có phiên pending cũ mang voice_id khác, đánh dấu bản cũ FAILED khi bị ghi đè
    prev_pending_before = SessionStoreService.get_confirmation(current_user_id)
    prev_pending_voice_id = (
        prev_pending_before.get("voice_id")
        if isinstance(prev_pending_before, dict)
        else None
    )

    try:
        prev_voice_ctx = (
            SessionStoreService.get_confirmation(f"voice_ctx:{current_user_id}")
            if not request.voice_id
            else None
        )
        # Bản web thu trực tiếp (WebSocket) không có voice_id: tạo Voice_Record song song với AI để không làm chậm
        live_record_task = None
        if is_voice and not request.voice_id and (request.text or "").strip():
            from app.services.voice_record_service import create_live_voice_record
            live_record_task = asyncio.create_task(
                asyncio.to_thread(create_live_voice_record, current_user_id, request.text)
            )
        nlp_start = time.perf_counter()
        result = await transaction_agent.run(
            user_id=current_user_id,
            text=request.text
        )
        nlp_elapsed_s = time.perf_counter() - nlp_start
        # Số đo từng bước trong Agent.run: lấy ra để lưu, không trả về app
        agent_steps = result.pop("_timing", None) if isinstance(result, dict) else None
        if isinstance(agent_steps, dict):
            agent_steps["pre_agent_ms"] = round((nlp_start - route_start) * 1000.0, 1)
        new_live_voice_id = None
        if live_record_task is not None:
            new_live_voice_id = await live_record_task
            if new_live_voice_id:
                request.voice_id = new_live_voice_id  # từ đây đi như luồng có file ghi âm (lưu bản nháp, gắn giao dịch khi xác nhận)
                if request.audio_ids:
                    from app.services.voice_upload_queue import attach_live_clips
                    await asyncio.to_thread(attach_live_clips, current_user_id, request.audio_ids, new_live_voice_id)

        input_method_val = "VOICE" if is_voice else "MANUAL"

        if (
            prev_pending_voice_id
            and prev_pending_voice_id != request.voice_id
            and isinstance(result, dict)
            and result.get("mcp_result", {}).get("status") == "waiting_confirmation"
        ):
            from app.services.voice_record_service import mark_voice_record_failed_bg
            if background_tasks is not None:
                background_tasks.add_task(
                    mark_voice_record_failed_bg,
                    int(prev_pending_voice_id),
                    current_user_id,
                    "Bị thay thế bởi giao dịch mới",
                )
            else:
                mark_voice_record_failed_bg(
                    int(prev_pending_voice_id),
                    current_user_id,
                    "Bị thay thế bởi giao dịch mới",
                )

        if request.voice_id:
            # Chạy sau khi đã trả kết quả (đúng thứ tự thêm), người dùng không phải chờ ghi DB
            background_tasks.add_task(
                apply_agent_result, request.voice_id, current_user_id, result, nlp_elapsed_s,
                time.perf_counter() - route_start, request.client_timing, agent_steps,
            )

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
                            "prompt_pruned": not cfg.is_unrestricted,
                            "input_tokens": in_tok,
                            "output_tokens": out_tok,
                            "total_tokens": tot_tok,
                            "llm_calls": tok_usage.get("llm_calls", 1),
                            "token_usage": tok_usage,
                            "voice_id": request.voice_id,
                            "input_method": input_method_val,
                            "steps": agent_steps,
                            "transport": last_call.get("transport"),
                        },
                        user_id=current_user_id,
                        status_code=200,
                        api_path="/api/v1.2/agent/messages",
                        duration_ms=float(lat_ms) if lat_ms is not None else None,
                    )
                except Exception as ex:
                    logger.debug(f"Không ghi được SystemLog token LLM: {ex}")

            background_tasks.add_task(_log_llm_token_usage)

        mcp_res_top = result.get("mcp_result") if isinstance(result, dict) else None
        is_ai_failed = bool(
            not result.get("success")
            or (
                isinstance(mcp_res_top, dict)
                and (mcp_res_top.get("success") is False or mcp_res_top.get("status") in ("error", "need_information"))
            )
        )

        # Tính một câu AI vào lượt hôm nay của quán: chỉ câu đã qua LLM và ra kết quả ("xác nhận" không có analysis)
        if not is_ai_failed and isinstance(analysis_data, dict) and background_tasks is not None:
            payer_id, usage_notice = await asyncio.to_thread(count_one, current_user_id)
            background_tasks.add_task(save_one, payer_id)
            if usage_notice:
                result["usage_notice"] = usage_notice

        if (
            prev_pending_voice_id
            and prev_pending_voice_id != request.voice_id
            and isinstance(result, dict)
            and result.get("mcp_result", {}).get("status") == "waiting_confirmation"
        ):
            from app.services.voice_record_service import mark_voice_record_failed_bg
            if background_tasks is not None:
                background_tasks.add_task(
                    mark_voice_record_failed_bg,
                    int(prev_pending_voice_id),
                    current_user_id,
                    "Bị thay thế bởi giao dịch mới",
                )
            else:
                mark_voice_record_failed_bg(
                    int(prev_pending_voice_id),
                    current_user_id,
                    "Bị thay thế bởi giao dịch mới",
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
            # Người dùng vừa nói lệnh voice bị lỗi / thiếu thông tin và gõ câu sửa lại ngay sau đó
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

        if new_live_voice_id and isinstance(result, dict):
            result["voice_id"] = new_live_voice_id  # app dùng lại khi "Tinh chỉnh" để không tạo thêm bản ghi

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
    Nội dung lưu vào Transaction.input_text của giao dịch ghi nợ / thu nợ / trả nợ:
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


@router.post("/agent/form-drafts")
async def form_draft(
    request: FormDraftRequest,
    current_user_id: int = Depends(get_current_user_id),
):
    """
    Nhập giao dịch bằng biểu mẫu (không gọi AI): cùng định dạng kết quả với /agent/messages,
    app đưa thẳng sang màn Xác nhận rồi /agent/pending-action/confirmation.
    Bảo toàn voice_id & snapshot AI nếu người dùng chuyển sang biểu mẫu để sửa lệnh giọng nói vừa nói.
    """
    _ensure_capture_access(current_user_id, mode="form")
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


@router.get("/agent/pending-action")
async def get_pending_action(
    current_user_id: int = Depends(get_current_user_id),
):
    """
    Lấy phiên giao dịch đang chờ xác nhận trên Redis (TTL 10 phút) để Mobile/Web
    khôi phục màn Xác nhận nếu người dùng lỡ tắt app / đóng tab / lưu tạm.
    """
    _ensure_capture_access(current_user_id, mode="any")
    pending, expires_in = SessionStoreService.get_confirmation_with_ttl(current_user_id)
    if not pending or not isinstance(pending, dict):
        return {"success": True, "has_pending": False, "expires_in_seconds": 0, "data": None}

    payload = pending.get("payload") if isinstance(pending.get("payload"), dict) else {}
    voice_id = pending.get("voice_id")
    input_method = pending.get("input_method") or ("VOICE" if voice_id else "MANUAL")
    transcript = (
        pending.get("text")
        or pending.get("raw_text")
        or payload.get("raw_text")
        or payload.get("input_text")
        or ""
    )
    mcp_result = {
        "status": "waiting_confirmation",
        "success": True,
        "intent": pending.get("intent"),
        "payload": payload,
        "message": pending.get("message") or "",
        "session_id": str(current_user_id),
        "voice_id": voice_id,
        "input_method": input_method,
    }
    return {
        "success": True,
        "has_pending": True,
        "expires_in_seconds": expires_in or 0,
        "data": {
            "session_id": str(current_user_id),
            "voice_id": voice_id,
            "input_method": input_method,
            "intent": pending.get("intent"),
            "text": transcript,
            "mcp_result": mcp_result,
            "payload": payload,
        },
    }


@router.post("/agent/pending-action/confirmation")
async def confirm_action(
    body: Optional[AgentConfirmRequest] = None,
    session_id: Optional[str] = Query(None),
    current_user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    _ensure_capture_access(current_user_id, mode="any")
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
    pending_payload_ref = pending.get("payload") or {}
    has_new_product = bool(pending_payload_ref.get("new_product")) or any(
        isinstance(it, dict) and it.get("new_product")
        for it in (pending_payload_ref.get("items") or [])
    )
    if has_new_product and not PermissionService.has_permission(current_user_id, "product:create"):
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
        # Tên hàng sửa thành hàng chưa có → thêm sản phẩm mới cùng giao dịch (hoặc báo rõ vì sao không được)
        new_product_error = await asyncio.to_thread(
            AgentConfirmService.attach_new_product_specs, db, current_user_id, intent, payload
        )
        if new_product_error:
            return new_product_error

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
        # Bản ghi của người khác thì bỏ: không gắn giao dịch, không ghi đè dữ liệu sửa lỗi AI của họ
        from app.services.voice_record_service import get_accessible_voice_id
        voice_id = await asyncio.to_thread(get_accessible_voice_id, db, voice_id, current_user_id)
        payload["voice_id"] = voice_id

    if intent == "ban_hang":
        # Kiểm tra lại giá sau khi người dùng có thể đã sửa
        if payload.get("items"):
            for it in payload["items"]:
                sp = it.get("unit_price")
                if sp is not None:
                    try:
                        sp_val = float(sp)
                    except (TypeError, ValueError):
                        sp_val = 0.0
                    if sp_val <= 0:
                        return {"success": False, "message": f"Giá bán của '{it.get('product_name') or 'sản phẩm'}' phải lớn hơn 0đ."}
        else:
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
        if payload.get("items"):
            for it in payload["items"]:
                try:
                    iq = float(it.get("quantity") or 0)
                except (TypeError, ValueError):
                    iq = 0.0
                if iq <= 0:
                    return {"success": False, "message": f"Số lượng nhập của '{it.get('product_name') or 'sản phẩm'}' phải lớn hơn 0."}
                ip = it.get("unit_price")
                if ip is not None:
                    try:
                        ip_val = float(ip)
                    except (TypeError, ValueError):
                        ip_val = 0.0
                    if ip_val <= 0:
                        return {"success": False, "message": f"Giá nhập của '{it.get('product_name') or 'sản phẩm'}' phải lớn hơn 0đ."}
        else:
            try:
                import_qty = float(payload.get("quantity") or 0)
            except (TypeError, ValueError):
                import_qty = 0.0
            if import_qty <= 0:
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
                "date": str(payload["date"]) if payload.get("date") else None,
            },
            "user_id": current_user_id
        })
        result = normalize_mcp_result(res)
    elif intent in ("thu_no_khach_hang", "thu_no_khach"):
        input_data = {
            "account_id": await asyncio.to_thread(_resolve_account_id, db, current_user_id, payload),
            "amount": payload.get("amount") or payload.get("original_amount"),
            "note": _debt_input_text(payload),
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
            "note": _debt_input_text(payload),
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
                logger.warning(f"Lỗi liên kết voice record {voice_id}: {e}", exc_info=True)
                # Phiên DB của request có thể đã hỏng (rollback treo): thử lại bằng phiên mới để không mất liên kết
                try:
                    from app.configs.database import SessionLocal
                    with SessionLocal() as retry_db:
                        link_voice_record_to_transaction(
                            db=retry_db,
                            voice_id=voice_id,
                            transaction_id=tx_id,
                            user_id=current_user_id,
                            status="SUCCESS",
                            final_intent=intent,
                        )
                except Exception as e2:
                    logger.error(f"Liên kết voice record {voice_id} thất bại cả lần thử lại: {e2}", exc_info=True)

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


@router.delete("/agent/pending-action")
async def cancel_action(
    session_id: Optional[str] = Query(None),
    current_user_id: int = Depends(get_current_user_id),
    db: Session = Depends(get_db)
):
    _ensure_capture_access(current_user_id, mode="any")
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
