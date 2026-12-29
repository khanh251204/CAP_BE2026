import asyncio
from typing import Any

from app.ai.intents.new_product_draft import (
    ASK_SALE_PRICE_KEY,
    SALE_PRICES_KEY,
    new_product_note,
    prepare_new_product,
    user_units_hint,
)
from app.ai.mcp.client import call_mcp_tool, normalize_mcp_result
from app.configs.database import get_db_session
from app.ai.intents.missing_info import ambiguous_partner
from app.services.draft_lookup_service import AmbiguousMatchError, DraftLookupService
from app.services.new_product_service import FLOW_PURCHASE, NEW_PRODUCT_KEY
from app.services.new_supplier_service import NEW_SUPPLIER_KEY, new_supplier_question
from app.services.sales_policy import (
    ERROR_INVALID_UNIT,
    order_total,
    is_unpaid_payment,
    is_partial_payment,
    resolve_order_paid,
    is_unit_valid,
    to_product_unit,
    invalid_unit_message,
)
from .validator import validate
from .payload import build_payload


def _lookup_supplier(user_id: int, supplier_name, supplier_id):
    """Tìm nhà cung cấp của user (không tự tạo mới). Trả về (id, name) hoặc (None, None)."""
    db = get_db_session()
    try:
        row = DraftLookupService.find_supplier(db, user_id, supplier_name, supplier_id)
        return (row.supplier_id, row.supplier_name) if row else (None, None)
    finally:
        db.close()


class MuaHangHandler:
    """
    Business workflow cho intent: mua_hang / nhap_hang (cùng một nghiệp vụ nhập hàng từ nhà cung cấp)
    1. Validate input entities
    2. Tra cứu sản phẩm qua MCP check_stock (khớp chính xác, tên mơ hồ thì hỏi lại)
       - Chưa có sản phẩm: chuẩn bị THÊM SẢN PHẨM MỚI (payload["new_product"]), tạo khi xác nhận
    3. Tra cứu Nhà cung cấp (chưa có thì hỏi tạo mới, tạo khi xác nhận)
    4. Xây dựng payload & tính tổng tiền / công nợ
    5. Trả về trạng thái chờ xác nhận (waiting_confirmation)
    """

    # Bắt buộc: product, quantity, giá nhập, đơn vị. Không lấy giá bán trong danh mục làm giá nhập.

    async def handle(
        self,
        user_id: int,
        entities: dict[str, Any],
        text: str,
        intent: str | None = None,
        business_type: str | None = None
    ) -> dict:
        intent = intent or "mua_hang"
        if isinstance(entities.get("items"), list) and len(entities["items"]) > 0:
            return await self._handle_multi_items(user_id, entities, text, intent, business_type)

        # 1. Validate
        val_result = validate(entities)
        if not val_result["success"]:
            return await self._ask_missing(user_id, entities, intent, val_result, business_type)

        # Số lượng nhập phải > 0
        try:
            qty_check = float(entities.get("quantity"))
        except (TypeError, ValueError):
            qty_check = 0.0
        if qty_check <= 0:
            return {
                "success": False,
                "status": "need_information",
                "intent": intent,
                "missing_fields": ["quantity"],
                "message": f"Số lượng nhập phải lớn hơn 0. Vui lòng nói rõ số lượng nhập."
            }

        product_name = entities.get("product")

        # 2. Tra cứu sản phẩm
        stock_payload: dict[str, Any] = {"product_name": product_name}
        if entities.get("product_id"):
            stock_payload["product_id"] = entities["product_id"]
        stock_result = normalize_mcp_result(await call_mcp_tool(
            "check_stock",
            {"payload": stock_payload, "user_id": user_id}
        ))

        new_product_spec = None
        if stock_result.get("success"):
            product = stock_result
        elif stock_result.get("status") == "product_not_found":
            queue = entities.get(SALE_PRICES_KEY) or []
            if queue and entities.get("sale_price") is None:
                entities = {**entities, "sale_price": queue[0]}
            prepared = prepare_new_product(
                FLOW_PURCHASE, intent, user_id, product_name, entities,
                business_type or stock_result.get("business_type"),
            )
            if "response" in prepared:
                return prepared["response"]
            new_product_spec = prepared["spec"]
            product = {
                "product_id": None,
                "product_name": new_product_spec["product_name"],
                "default_unit": new_product_spec["default_unit"],
                "unit_price": None,
            }
        else:
            stock_result.setdefault("intent", intent)
            return stock_result

        # Đơn vị nhập phải khớp đơn vị tính của sản phẩm (chỉ với sản phẩm đã có trong DB)
        product_unit = product.get("default_unit")
        if not new_product_spec and not entities.get("unit"):
            hint = (
                f"Sản phẩm này đang tính theo '{product_unit}'."
                if product_unit
                else f"Sản phẩm này chưa có đơn vị tính, các đơn vị bạn đang dùng: {await asyncio.to_thread(user_units_hint, user_id)}."
            )
            return {
                "success": False,
                "status": "need_information",
                "intent": intent,
                "missing_fields": ["unit"],
                "product_name": product["product_name"],
                "message": (
                    f"Bạn chưa nói đơn vị tính khi nhập '{product['product_name']}'. "
                    f"{hint} "
                    f"Ví dụ: \"nhập {entities.get('quantity')} {product_unit or 'cái'} {product['product_name']} giá ...\"."
                ),
            }
        # Quy đổi đơn vị cùng loại (kg <-> g, lít <-> ml...); khác loại mới báo lỗi
        converted = entities if new_product_spec else to_product_unit(entities, product_unit, product.get("units"))
        if converted is None:
            return {
                "success": False,
                "status": "invalid_unit",
                "error_code": ERROR_INVALID_UNIT,
                "intent": intent,
                "product_name": product["product_name"],
                "unit_requested": entities.get("unit"),
                "default_unit": product_unit,
                "message": invalid_unit_message(product["product_name"], entities.get("unit"), product_unit, product.get("units")),
            }
        entities = converted
        if not new_product_spec and product_unit:
            # Dùng đúng cách viết đơn vị trong DB
            entities = {**entities, "unit": product_unit}

        # 3. Payload cơ bản
        payload = build_payload(entities=entities, text=text)
        payload["product_name"] = product["product_name"]
        if product.get("product_id"):
            payload["product_id"] = product["product_id"]
        if new_product_spec:
            payload[NEW_PRODUCT_KEY] = new_product_spec
        if not payload.get("unit") and product.get("default_unit"):
            payload["unit"] = product["default_unit"]

        # 4. Nhà cung cấp: chưa có thì hỏi tạo mới, tạo thật khi người dùng xác nhận
        supplier_name = entities.get("supplier") or entities.get("supplier_name") or entities.get("vendor")
        supplier_id = entities.get("supplier_id")
        is_new_supplier = False
        if supplier_id or supplier_name:
            try:
                found_id, found_name = await asyncio.to_thread(_lookup_supplier, user_id, supplier_name, supplier_id)
            except AmbiguousMatchError as amb:
                return ambiguous_partner(intent, "supplier", amb)
            if not found_id and supplier_name:
                supplier_id = None
                is_new_supplier = True
            else:
                supplier_id, supplier_name = found_id or supplier_id, found_name or supplier_name
        if supplier_id:
            payload["supplier_id"] = supplier_id
        if supplier_name:
            payload["supplier_name"] = supplier_name
        if is_new_supplier:
            payload[NEW_SUPPLIER_KEY] = True

        # 5. Giá, số lượng, tổng tiền, thanh toán / công nợ
        unit_price = payload.get("unit_price")

        # Giá nhập phải > 0 (giá 0đ hoặc âm -> không cho nhập)
        if unit_price is not None:
            try:
                price_ok = float(unit_price) > 0
            except (ValueError, TypeError):
                price_ok = False
            if not price_ok:
                return {
                    "success": False,
                    "status": "invalid_price",
                    "intent": intent,
                    "missing_fields": ["price"],
                    "message": "Giá nhập phải lớn hơn 0đ. Vui lòng nói rõ giá nhập."
                }

        try:
            qty = float(payload.get("quantity", 1))
        except (ValueError, TypeError):
            qty = 1.0

        total_amount = order_total(entities.get("total_price"), unit_price, qty)
        if total_amount is not None:
            payload["total_amount"] = total_amount

        is_unpaid = is_unpaid_payment(entities.get("payment"))
        # Trả trước một phần: "trả trước 2 triệu" (amount_paid) / "trả một nửa" (amount_paid_ratio x tổng tiền)
        amount_paid = resolve_order_paid(entities, total_amount)
        if amount_paid is None and is_unpaid:
            amount_paid = 0.0
        if amount_paid is None and is_partial_payment(entities.get("payment")):
            return {
                "success": False,
                "status": "need_information",
                "intent": intent,
                "missing_fields": ["amount_paid"],
                "message": (
                    "Mới trả nhà cung cấp một phần: đã trả bao nhiêu tiền? Bạn nói lại cả câu kèm số tiền, "
                    "ví dụ: \"nhập 10 thùng bia 3 triệu của anh Tâm, trả trước 1 triệu\"."
                ),
            }
        if amount_paid is not None:
            payload["amount_paid"] = amount_paid

        unpaid_val = None
        if total_amount is not None:
            if amount_paid is not None:
                unpaid_val = total_amount - amount_paid
            elif is_unpaid:
                unpaid_val = total_amount

        # Đã biết số tiền trả thì chỉ có nợ khi còn thiếu
        if amount_paid is not None and unpaid_val is not None:
            has_debt = unpaid_val > 0
        else:
            has_debt = is_unpaid or (unpaid_val is not None and unpaid_val > 0)
        if has_debt and not supplier_id and not is_new_supplier:
            return {
                "success": False,
                "status": "need_information",
                "intent": intent,
                "missing_fields": ["supplier"],
                "message": f"Đơn nhập hàng chưa thanh toán đủ / ghi nợ cần có thông tin Nhà cung cấp để ghi nợ."
            }

        price_text = f"{float(unit_price):,.0f}đ/{payload.get('unit') or ''}" if unit_price is not None else ""

        debt_info = ""
        if has_debt:
            supplier_label = f" cho NCC '{supplier_name}'" if supplier_name else ""
            if unpaid_val is not None and unpaid_val > 0 and amount_paid:
                debt_info = f" (Đã trả {amount_paid:,.0f}đ - ghi nợ{supplier_label}: {unpaid_val:,.0f}đ)"
            elif unpaid_val is not None and unpaid_val > 0:
                debt_info = f" (Chưa trả tiền - ghi nợ{supplier_label}: {unpaid_val:,.0f}đ)"
            else:
                debt_info = f" (Chưa trả tiền - ghi nợ{supplier_label})"

        supplier_info = f" từ nhà cung cấp '{supplier_name}'" if supplier_name else ""
        new_note = new_product_note(new_product_spec) if new_product_spec else ""

        return {
            "success": True,
            "status": "waiting_confirmation",
            "intent": intent,
            "action": "import_inventory",
            "new_product": new_product_spec,
            "payload": payload,
            "new_supplier": is_new_supplier,
            "message": (
                f"{new_supplier_question(supplier_name) if is_new_supplier else ''}"
                f"{'Nếu đồng ý, hệ thống sẽ tạo nhà cung cấp và ' if is_new_supplier else 'Bạn có chắc muốn '}"
                f"nhập "
                f"{payload['quantity']} "
                f"{payload.get('unit') or ''} '{product['product_name']}'"
                f"{supplier_info}"
                f"{' với giá ' + price_text if price_text else ''}"
                f"{debt_info}{new_note}{'.' if is_new_supplier else ' không?'}"
            )
        }

    async def _ask_missing(
        self,
        user_id: int,
        entities: dict[str, Any],
        intent: str,
        val_result: dict,
        business_type: str | None = None,
    ) -> dict:
        """
        Câu hỏi khi thiếu thông tin. Nhập bằng giọng nói / câu chữ mà chưa nói giá nhập: tra danh mục luôn,
        sản phẩm MỚI thì hỏi cả giá nhập lẫn giá bán trong một lần; sản phẩm đã có thì chỉ hỏi phần còn thiếu.
        """
        missing = val_result["missing_fields"]
        ask = {
            "success": False,
            "status": "need_information",
            "intent": intent,
            "missing_fields": missing,
            "message": val_result["message"],
        }
        product_name = entities.get("product")
        if not product_name or "price" not in missing or not entities.get(ASK_SALE_PRICE_KEY):
            return ask

        stock_payload: dict[str, Any] = {"product_name": product_name}
        if entities.get("product_id"):
            stock_payload["product_id"] = entities["product_id"]
        stock_result = normalize_mcp_result(await call_mcp_tool(
            "check_stock",
            {"payload": stock_payload, "user_id": user_id}
        ))
        if stock_result.get("status") != "product_not_found":
            return ask

        queue = entities.get(SALE_PRICES_KEY) or []
        if queue and entities.get("sale_price") is None:
            entities = {**entities, "sale_price": queue[0]}
        response = prepare_new_product(
            FLOW_PURCHASE, intent, user_id, product_name, entities,
            business_type or stock_result.get("business_type"),
        ).get("response")
        if not response:
            return ask
        if response.get("status") == "need_information" and "quantity" in missing:
            response = {
                **response,
                "missing_fields": ["quantity", *response["missing_fields"]],
                "message": f"Bạn chưa nói số lượng. {response['message']}",
            }
        return response

    async def _handle_multi_items(
        self,
        user_id: int,
        entities: dict[str, Any],
        text: str,
        intent: str,
        business_type: str | None = None,
    ) -> dict:
        """Xử lý nhập hàng nhiều sản phẩm cùng lúc (từ biểu mẫu gõ nhanh hoặc AI multi-item)."""
        from decimal import Decimal

        raw_items = entities.get("items") or []
        resolved_items: list[dict[str, Any]] = []
        new_products: list[dict[str, Any]] = []
        sale_queue = list(entities.get(SALE_PRICES_KEY) or [])

        for idx, raw_it in enumerate(raw_items):
            it = dict(raw_it)
            if not it.get("product") and it.get("product_name"):
                it["product"] = it["product_name"]

            val_result = validate(it)
            if not val_result["success"]:
                return {
                    "success": False,
                    "status": "need_information",
                    "intent": intent,
                    "missing_fields": val_result["missing_fields"],
                    "message": f"Sản phẩm thứ {idx + 1}: {val_result['message']}",
                }

            try:
                qty_check = float(it.get("quantity"))
            except (TypeError, ValueError):
                qty_check = 0.0
            if qty_check <= 0:
                return {
                    "success": False,
                    "status": "need_information",
                    "intent": intent,
                    "missing_fields": ["quantity"],
                    "message": f"Số lượng nhập của '{it.get('product')}' phải lớn hơn 0.",
                }

            product_name = it.get("product")
            stock_payload: dict[str, Any] = {"product_name": product_name}
            if it.get("product_id"):
                stock_payload["product_id"] = it["product_id"]
            stock_result = normalize_mcp_result(await call_mcp_tool(
                "check_stock",
                {"payload": stock_payload, "user_id": user_id},
            ))

            new_product_spec = None
            if stock_result.get("success"):
                product = stock_result
            elif stock_result.get("status") == "product_not_found":
                if entities.get(ASK_SALE_PRICE_KEY):
                    it[ASK_SALE_PRICE_KEY] = True
                if it.get("sale_price") is None and sale_queue:
                    it["sale_price"] = sale_queue.pop(0)  # mỗi sản phẩm mới dùng lần lượt một giá bán
                prepared = prepare_new_product(
                    FLOW_PURCHASE, intent, user_id, product_name, it,
                    business_type or stock_result.get("business_type"),
                )
                if "response" in prepared:
                    return prepared["response"]
                new_product_spec = prepared["spec"]
                new_products.append(new_product_spec)
                product = {
                    "product_id": None,
                    "product_name": new_product_spec["product_name"],
                    "default_unit": new_product_spec["default_unit"],
                    "unit_price": None,
                }
            else:
                stock_result.setdefault("intent", intent)
                return stock_result

            product_unit = product.get("default_unit")
            if not new_product_spec and not it.get("unit"):
                return {
                    "success": False,
                    "status": "need_information",
                    "intent": intent,
                    "missing_fields": ["unit"],
                    "product_name": product["product_name"],
                    "message": f"Bạn chưa chọn đơn vị tính khi nhập '{product['product_name']}'.",
                }

            converted = it if new_product_spec else to_product_unit(it, product_unit, product.get("units"))
            if converted is None:
                return {
                    "success": False,
                    "status": "invalid_unit",
                    "error_code": ERROR_INVALID_UNIT,
                    "intent": intent,
                    "product_name": product["product_name"],
                    "unit_requested": it.get("unit"),
                    "default_unit": product_unit,
                    "message": invalid_unit_message(product["product_name"], it.get("unit"), product_unit, product.get("units")),
                }
            it = converted
            if not new_product_spec and product_unit:
                it["unit"] = product_unit

            unit_price = it.get("unit_price") if it.get("unit_price") is not None else it.get("price")
            try:
                price_ok = unit_price is not None and float(unit_price) > 0
            except (ValueError, TypeError):
                price_ok = False
            if not price_ok:
                return {
                    "success": False,
                    "status": "invalid_price",
                    "intent": intent,
                    "missing_fields": ["price"],
                    "message": f"Giá nhập của '{product['product_name']}' phải lớn hơn 0đ.",
                }

            qty = float(it.get("quantity", 1))
            subtotal = order_total(it.get("total_price"), unit_price, qty)
            if subtotal is None:
                subtotal = float(Decimal(str(qty)) * Decimal(str(unit_price)))

            resolved_items.append({
                "product_id": product.get("product_id"),
                "product_name": product["product_name"],
                "quantity": qty,
                "unit": it.get("unit") or product_unit or "",
                "unit_price": float(unit_price),
                "subtotal": float(subtotal),
                **({"new_product": new_product_spec} if new_product_spec else {}),
            })

        supplier_name = entities.get("supplier") or entities.get("supplier_name") or entities.get("vendor")
        supplier_id = entities.get("supplier_id")
        is_new_supplier = False
        if supplier_id or supplier_name:
            try:
                found_id, found_name = await asyncio.to_thread(_lookup_supplier, user_id, supplier_name, supplier_id)
            except AmbiguousMatchError as amb:
                return ambiguous_partner(intent, "supplier", amb)
            if not found_id and supplier_name:
                supplier_id = None
                is_new_supplier = True
            else:
                supplier_id, supplier_name = found_id or supplier_id, found_name or supplier_name

        total_amount = float(sum(Decimal(str(it["subtotal"])) for it in resolved_items))
        is_unpaid = is_unpaid_payment(entities.get("payment"))
        amount_paid = resolve_order_paid(entities, total_amount)
        if amount_paid is None and is_unpaid:
            amount_paid = 0.0
        if amount_paid is None and is_partial_payment(entities.get("payment")):
            return {
                "success": False,
                "status": "need_information",
                "intent": intent,
                "missing_fields": ["amount_paid"],
                "message": "Mới trả nhà cung cấp một phần: đã trả bao nhiêu tiền?",
            }

        unpaid_val = (total_amount - amount_paid) if amount_paid is not None else (total_amount if is_unpaid else None)
        has_debt = (unpaid_val > 0) if (amount_paid is not None and unpaid_val is not None) else (is_unpaid or (unpaid_val is not None and unpaid_val > 0))
        if has_debt and not supplier_id and not is_new_supplier:
            return {
                "success": False,
                "status": "need_information",
                "intent": intent,
                "missing_fields": ["supplier"],
                "message": "Đơn nhập hàng chưa thanh toán đủ / ghi nợ cần có thông tin Nhà cung cấp để ghi nợ.",
            }

        payload: dict[str, Any] = {
            "items": resolved_items,
            "total_amount": total_amount,
            "payment_status": entities.get("payment"),
            "date": entities.get("date"),
            "input_text": text,
        }
        if supplier_id:
            payload["supplier_id"] = supplier_id
        if supplier_name:
            payload["supplier_name"] = supplier_name
        if is_new_supplier:
            payload[NEW_SUPPLIER_KEY] = True
        if amount_paid is not None:
            payload["amount_paid"] = amount_paid
        if len(new_products) == 1:
            payload[NEW_PRODUCT_KEY] = new_products[0]

        items_summary = ", ".join(
            f"{it['quantity']:g} {it['unit']} {it['product_name']}".strip()
            for it in resolved_items
        )
        return {
            "success": True,
            "status": "waiting_confirmation",
            "intent": intent,
            "action": "import_inventory",
            "new_product": new_products[0] if len(new_products) == 1 else None,
            "payload": payload,
            "new_supplier": is_new_supplier,
            "message": (
                f"{new_supplier_question(supplier_name) if is_new_supplier else ''}"
                f"{'Nếu đồng ý, hệ thống sẽ tạo nhà cung cấp và ' if is_new_supplier else 'Bạn có chắc muốn '}"
                f"{'nhập nợ ' if has_debt else 'nhập '}"
                f"{items_summary} (tổng {total_amount:,.0f}đ)?"
            ),
        }
