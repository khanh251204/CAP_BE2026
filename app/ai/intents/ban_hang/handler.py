import asyncio
import re
from typing import Any

from app.ai.intents.new_product_draft import new_product_note, prepare_new_product, user_units_hint
from app.ai.mcp.client import call_mcp_tool, normalize_mcp_result
from app.services.new_product_service import FLOW_SALE, NEW_PRODUCT_KEY
from app.services.new_customer_service import NEW_CUSTOMER_KEY, new_customer_question
from app.configs.database import get_db_session
from app.repositories.inventory.inventory_lookup_repo import (
    InventoryLookupRepository,
    AmbiguousMatchError,
)
from app.services.sales_policy import (
    STRICT,
    MADE_TO_ORDER,
    NO_INVENTORY,
    RAW_MATERIAL_BLOCKED,
    ERROR_INSUFFICIENT_STOCK,
    ERROR_CANNOT_SELL_RAW_MATERIAL,
    ERROR_INVALID_UNIT,
    get_sale_stock_policy,
    is_unit_valid,
    to_product_unit,
    unit_catalog_price,
    invalid_unit_message,
    normalize_business_type,
    is_unpaid_payment,
    is_partial_payment,
    resolve_order_paid,
    resolve_payment,
    order_total,
)
from app.services.bom_service import (
    ERROR_INSUFFICIENT_MATERIAL,
    aggregate_material_needs,
    find_shortages,
    materials_text,
    needs_to_json,
    shortage_message,
)
from .validator import validate
from .payload import build_payload


def _resolve_unit_from_text(
    requested_unit: Any,
    text: str,
    product_unit: str | None,
    extra_units: list | None = None,
) -> str | None:
    """Fallback trích đơn vị tính từ câu gốc nếu LLM bỏ sót `unit` nhưng người dùng có nói rõ."""
    if requested_unit not in (None, ""):
        return str(requested_unit)
    raw = str(text or "").strip().lower()
    if not raw:
        return None
    candidates: list[str] = []
    if product_unit:
        candidates.append(str(product_unit).strip())
    for u in extra_units or []:
        if isinstance(u, dict) and u.get("unit_name"):
            candidates.append(str(u["unit_name"]).strip())
    for cand in candidates:
        if not cand:
            continue
        pattern = rf"(?:^|\s|\d){re.escape(cand.lower())}(?:\s|$|,|\.)"
        if re.search(pattern, raw):
            return cand
    return None


def _lookup_customer(user_id: int, customer_name: str) -> tuple:
    """Tìm khách hàng của user (không tự tạo mới). Trả về (id, name) hoặc ném AmbiguousMatchError."""
    db = get_db_session()
    try:
        customer = InventoryLookupRepository(db).get_customer_by_name(user_id, str(customer_name))
        if customer:
            return customer.customer_id, customer.customer_name
        return None, None
    finally:
        db.close()


def _user_business_type(user_id: int) -> str:
    from app.services.sales_policy import get_user_business_type

    db = get_db_session()
    try:
        return get_user_business_type(db, user_id)
    finally:
        db.close()


class BanHangHandler:
    """
    Business workflow cho intent: ban_hang
    Điều phối:
    1. Validate input entities
    2. Kiểm tra tồn kho qua MCP check_stock + áp dụng quy tắc business_type/product_type
    3. Tra cứu Khách hàng
    4. Xây dựng payload & tính toán đơn giá, công nợ / tổng tiền
    5. Trả về trạng thái chờ xác nhận (waiting_confirmation)

    Quy tắc tồn kho dùng chung với InventoryService.sell_goods (app/services/sales_policy.py)
    để bản nháp và bước xác nhận luôn cho cùng một kết quả.
    """

    async def handle(
        self,
        user_id: int,
        entities: dict[str, Any],
        text: str,
        intent: str = "ban_hang",
        business_type: str | None = None
    ) -> dict:
        # LLM bỏ sót payment nhưng câu có "bán chịu", "ghi sổ"... -> PENDING.
        # Ghi vào entities để payload.payment_status (bước xác nhận) cùng kết quả với bản nháp.
        entities = {**entities, "payment": resolve_payment(entities.get("payment"), text)}

        if isinstance(entities.get("items"), list) and len(entities["items"]) > 0:
            return await self._handle_multi_items(user_id, entities, text, intent, business_type)

        # Dịch vụ ("Cắt tóc 80k", "Sửa xe 200k") không có số lượng: mặc định 1 lần.
        # Các loại hình khác vẫn phải nói số lượng vì nó quyết định tồn kho và số tiền.
        if entities.get("product") and entities.get("quantity") in (None, ""):
            bt = business_type or await asyncio.to_thread(_user_business_type, user_id)
            if normalize_business_type(bt) == "SERVICE":
                entities = {**entities, "quantity": 1}

        # 1. Validate
        val_result = validate(entities)
        if not val_result["success"]:
            return {
                "success": False,
                "status": "need_information",
                "intent": intent,
                "missing_fields": val_result["missing_fields"],
                "message": val_result["message"]
            }

        product_name = entities.get("product")
        quantity_requested = entities.get("quantity", 0)

        # 2. Tra cứu sản phẩm & tồn kho
        stock_payload = {"product_name": product_name}
        if entities.get("product_id"):
            stock_payload["product_id"] = entities["product_id"]
        stock_call = await call_mcp_tool(
            "check_stock",
            {
                "payload": stock_payload,
                "user_id": user_id
            }
        )
        stock_result = normalize_mcp_result(stock_call)

        new_product_spec = None
        if not stock_result.get("success"):
            if stock_result.get("status") != "product_not_found":
                stock_result.setdefault("intent", intent)
                return stock_result
            # Sản phẩm / dịch vụ chưa có: PRODUCER & SERVICE được thêm mới khi xác nhận
            found_bt = business_type or stock_result.get("business_type")
            prepared = prepare_new_product(FLOW_SALE, intent, user_id, product_name, entities, found_bt)
            if "response" in prepared:
                return prepared["response"]
            new_product_spec = prepared["spec"]
            stock_result = {
                "success": True,
                "product_id": None,
                "product_name": new_product_spec["product_name"],
                "quantity": 0,
                "unit_price": new_product_spec["unit_price"],
                "default_unit": new_product_spec["default_unit"],
                "product_type": new_product_spec["product_type"],
                "business_type": found_bt,
            }

        # Dùng tên chuẩn trong DB thay vì tên LLM trích xuất
        product_name = stock_result.get("product_name") or product_name
        stock_quantity = stock_result.get("quantity", 0)

        try:
            qty_requested = float(quantity_requested)
            qty_in_stock = float(stock_quantity)
        except (TypeError, ValueError):
            qty_requested = 0
            qty_in_stock = 0

        if qty_requested <= 0:
            return {
                "success": False,
                "status": "need_information",
                "intent": intent,
                "missing_fields": ["quantity"],
                "message": "Số lượng bán phải lớn hơn 0."
            }

        # business_type lấy từ bảng User (check_stock trả về); tham số truyền vào chỉ để ghi đè khi test
        business_type = normalize_business_type(business_type or stock_result.get("business_type"))
        policy = get_sale_stock_policy(business_type, stock_result.get("product_type"))

        if policy == RAW_MATERIAL_BLOCKED:
            return {
                "success": False,
                "status": ERROR_CANNOT_SELL_RAW_MATERIAL,
                "error_code": ERROR_CANNOT_SELL_RAW_MATERIAL,
                "intent": intent,
                "product_name": product_name,
                "message": f"Sản phẩm '{product_name}' là nguyên liệu sản xuất (RAW_MATERIAL), không thể bán trực tiếp dưới dạng thành phẩm."
            }

        # Đơn vị bán phải khớp đơn vị tính của sản phẩm (chỉ với sản phẩm đã có trong DB)
        product_unit = stock_result.get("default_unit")
        requested_unit = _resolve_unit_from_text(
            entities.get("unit"), text, product_unit, stock_result.get("units")
        )
        if requested_unit and not entities.get("unit"):
            entities = {**entities, "unit": requested_unit}

        # Thiếu đơn vị -> hỏi lại kèm gợi ý (dịch vụ thì bỏ qua, vd. "Cắt tóc 80k")
        if not new_product_spec and not requested_unit and policy != NO_INVENTORY:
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
                "product_name": product_name,
                "message": (
                    f"Bạn chưa nói đơn vị tính khi bán '{product_name}'. "
                    f"{hint} "
                    f"Ví dụ: \"bán {qty_requested:g} {product_unit or 'cái'} {product_name}\"."
                ),
            }
        # Nếu bán theo đơn vị quy đổi có giá riêng (vd 1 thùng = 210k rẻ hơn 24 lon) và người dùng không nói giá -> dùng giá riêng đó
        if (
            not new_product_spec
            and entities.get("price") in (None, "")
            and entities.get("unit_price") in (None, "")
            and entities.get("total_price") in (None, "")
        ):
            special_price = unit_catalog_price(requested_unit, stock_result.get("units"))
            if special_price is not None:
                from decimal import Decimal
                entities = {
                    **entities,
                    "price": float(special_price),
                    "total_price": float(Decimal(str(qty_requested)) * special_price),
                }
        # "bán 2 lạng thịt" với sản phẩm tính theo kg -> quy đổi; khác loại đơn vị mới báo lỗi
        converted = entities if new_product_spec else to_product_unit(entities, product_unit, stock_result.get("units"))
        if converted is None:
            return {
                "success": False,
                "status": "invalid_unit",
                "error_code": ERROR_INVALID_UNIT,
                "intent": intent,
                "product_name": product_name,
                "unit_requested": requested_unit,
                "default_unit": product_unit,
                "message": invalid_unit_message(product_name, requested_unit, product_unit, stock_result.get("units")),
            }
        entities = converted
        qty_requested = float(entities.get("quantity") or qty_requested)
        if not new_product_spec and product_unit:
            # Dùng đúng cách viết đơn vị trong DB (vd. "Lon" thay vì "lon")
            entities = {**entities, "unit": product_unit}

        unit_label = entities.get("unit") or product_unit or ""
        if policy == STRICT and qty_requested > qty_in_stock:
            return {
                "success": False,
                "status": "out_of_stock",
                "error_code": ERROR_INSUFFICIENT_STOCK,
                "intent": intent,
                "product_name": product_name,
                "quantity_requested": qty_requested,
                "quantity_in_stock": qty_in_stock,
                "message": (
                    f"Hàng không đủ! "
                    f"'{product_name}' còn {qty_in_stock:g} {unit_label}, "
                    f"bạn muốn bán {qty_requested:g} {unit_label}."
                )
            }

        # Thành phẩm làm theo đơn có định mức: phần thiếu kho phải đủ nguyên liệu (cùng quy tắc với sell_goods)
        material_needs = []
        produce_qty = qty_requested - max(qty_in_stock, 0)
        if policy == MADE_TO_ORDER and produce_qty > 0 and not new_product_spec:
            if stock_result.get("bom"):
                lines = stock_result["bom"]
                stock_by_id = {line["material_product_id"]: line.get("quantity_in_stock", 0) for line in lines}
                material_needs = aggregate_material_needs([(produce_qty, lines)])
                shortages = find_shortages(material_needs, stock_by_id.get)
                if shortages:
                    return {
                        "success": False,
                        "status": "insufficient_material",
                        "error_code": ERROR_INSUFFICIENT_MATERIAL,
                        "intent": intent,
                        "product_name": product_name,
                        "shortages": needs_to_json(shortages),
                        "message": shortage_message(shortages, f"{produce_qty:g} {unit_label} {product_name}".replace("  ", " ")),
                    }
            else:
                return {
                    "success": False,
                    "status": "out_of_stock",
                    "error_code": ERROR_INSUFFICIENT_STOCK,
                    "intent": intent,
                    "product_name": product_name,
                    "quantity_requested": qty_requested,
                    "quantity_in_stock": qty_in_stock,
                    "message": (
                        f"Hàng không đủ! '{product_name}' còn {qty_in_stock:g} {unit_label} "
                        f"và chưa khai báo định mức nguyên liệu để chế biến."
                    ),
                }

        # 3. Tìm Khách hàng (không tự tạo mới)
        customer_name = entities.get("customer") or entities.get("customer_name")
        customer_id = entities.get("customer_id")
        is_new_customer = False

        if not customer_id and customer_name:
            try:
                found_id, found_name = await asyncio.to_thread(_lookup_customer, user_id, customer_name)
            except AmbiguousMatchError as amb:
                return {
                    "success": False,
                    "status": "need_information",
                    "intent": intent,
                    "missing_fields": ["customer"],
                    "candidates": amb.candidates,
                    "message": str(amb)
                }
            if found_id:
                customer_id, customer_name = found_id, found_name
            else:
                # Chưa có khách hàng: hỏi tạo mới, tạo thật khi người dùng xác nhận
                is_new_customer = True

        payload = build_payload(entities=entities, text=text)
        payload["product_name"] = product_name
        if new_product_spec:
            payload[NEW_PRODUCT_KEY] = new_product_spec
        if stock_result.get("product_id"):
            payload["product_id"] = stock_result["product_id"]
        if customer_id:
            payload["customer_id"] = customer_id
        if customer_name:
            payload["customer_name"] = customer_name
        if is_new_customer:
            payload[NEW_CUSTOMER_KEY] = True

        # Đơn giá & đơn vị tính mặc định từ sản phẩm nếu chưa có
        if not payload.get("unit") and stock_result.get("default_unit"):
            payload["unit"] = stock_result["default_unit"]

        unit_price = payload.get("unit_price")
        price_from_catalog = False
        if unit_price is None and stock_result.get("unit_price"):
            unit_price = stock_result["unit_price"]
            payload["unit_price"] = unit_price
            price_from_catalog = True

        # Giá bán phải > 0: không nói giá và danh mục chưa có giá / giá 0đ -> hỏi giá bán
        try:
            price_ok = unit_price is not None and float(unit_price) > 0
        except (ValueError, TypeError):
            price_ok = False
        if not price_ok:
            if unit_price is None:
                message = f"Sản phẩm '{product_name}' chưa có giá bán trong danh mục. Vui lòng nói rõ giá bán."
            elif price_from_catalog:
                message = f"Sản phẩm '{product_name}' đang có giá 0đ trong danh mục. Vui lòng nói rõ giá bán."
            else:
                message = "Giá bán phải lớn hơn 0đ. Vui lòng nói rõ giá bán."
            return {
                "success": False,
                "status": "invalid_price",
                "intent": intent,
                "missing_fields": ["price"],
                "product_name": product_name,
                "message": message,
            }

        # 4. Tổng tiền và thanh toán / công nợ
        total_amount = order_total(entities.get("total_price"), unit_price, qty_requested)
        if total_amount is not None:
            payload["total_amount"] = total_amount

        is_unpaid = is_unpaid_payment(entities.get("payment"))

        # Trả trước một phần: "mới trả 20k" (amount_paid) / "trả một nửa" (amount_paid_ratio x tổng tiền)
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
                    "Khách mới trả một phần: khách đã trả bao nhiêu tiền? Bạn nói lại cả câu kèm số tiền, "
                    "ví dụ: \"bán cho bà Hoa 3 lốc sữa chua 84k, bà trả 20k\"."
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

        # Đã biết số tiền trả thì chỉ có nợ khi còn thiếu ("đưa trước 200k còn lại ghi nợ")
        if amount_paid is not None and unpaid_val is not None:
            has_debt = unpaid_val > 0
        else:
            has_debt = is_unpaid or (unpaid_val is not None and unpaid_val > 0)

        # Phát sinh nợ nhưng không có khách hàng -> cần khách hàng để ghi nợ
        if has_debt and not customer_id and not is_new_customer:
            return {
                "success": False,
                "status": "need_information",
                "intent": intent,
                "missing_fields": ["customer"],
                "message": "Đơn hàng bán chưa thanh toán đủ / ghi nợ cần có thông tin Khách hàng để ghi nợ."
            }

        price_text = (
            f"{float(unit_price):,.0f}đ/{payload.get('unit') or ''}"
            if unit_price is not None
            else ""
        )

        debt_info = ""
        if has_debt:
            cust_label = f" cho khách '{customer_name}'" if customer_name else ""
            if unpaid_val is not None and unpaid_val > 0 and amount_paid:
                debt_info = f" (Đã trả {amount_paid:,.0f}đ - ghi nợ{cust_label}: {unpaid_val:,.0f}đ)"
            elif unpaid_val is not None and unpaid_val > 0:
                debt_info = f" (Chưa thanh toán - ghi nợ{cust_label}: {unpaid_val:,.0f}đ)"
            else:
                debt_info = f" (Chưa thanh toán - ghi nợ{cust_label})"

        stock_suffix = ""
        if material_needs:
            stock_suffix = f" (chế biến theo định mức, dùng {materials_text(material_needs)})"
        elif policy == MADE_TO_ORDER and qty_in_stock < qty_requested:
            # Chưa khai báo định mức: nhắc để chủ quán biết kho nguyên liệu sẽ không bị trừ
            stock_suffix = (
                " (chế biến/sản xuất theo yêu cầu; món này chưa khai báo định mức nguyên liệu "
                "nên kho nguyên liệu sẽ không bị trừ)"
            )
        elif policy != NO_INVENTORY:
            stock_suffix = f" (còn {qty_in_stock:g} trong kho)"

        if new_product_spec:
            stock_suffix = new_product_note(new_product_spec)

        return {
            "success": True,
            "status": "waiting_confirmation",
            "intent": intent,
            "action": "export_inventory",
            "new_product": new_product_spec,
            "payload": payload,
            "new_customer": is_new_customer,
            "materials": needs_to_json(material_needs),
            # Thành phẩm làm theo đơn nhưng chưa có định mức -> app có thể gợi ý khai báo
            "bom_missing": bool(
                policy == MADE_TO_ORDER and produce_qty > 0 and not new_product_spec and not stock_result.get("bom")
            ),
            "message": (
                f"{new_customer_question(customer_name) if is_new_customer else ''}"
                f"{'Nếu đồng ý, hệ thống sẽ tạo khách hàng và ' if is_new_customer else 'Bạn có chắc muốn '}"
                f"{'bán nợ ' if has_debt else 'bán '}"
                f"{payload['quantity']} "
                f"{payload.get('unit') or ''} "
                f"{payload['product_name']}"
                f"{' với giá ' + price_text if price_text else ''}"
                f"{debt_info}"
                f"{stock_suffix}?"
            )
        }

    async def _handle_multi_items(
        self,
        user_id: int,
        entities: dict[str, Any],
        text: str,
        intent: str,
        business_type: str | None = None,
    ) -> dict:
        """Xử lý bán hàng nhiều sản phẩm cùng lúc (từ biểu mẫu gõ nhanh hoặc AI multi-item)."""
        from decimal import Decimal

        raw_items = entities.get("items") or []
        resolved_items: list[dict[str, Any]] = []
        requested_by_pid: dict[int, float] = {}
        new_products: list[dict[str, Any]] = []
        bom_pairs: list[tuple[float, list]] = []
        mat_stock_by_id: dict[int, float] = {}
        made_labels: list[str] = []
        bom_missing_any = False

        for idx, raw_it in enumerate(raw_items):
            it = dict(raw_it)
            if not it.get("product") and it.get("product_name"):
                it["product"] = it["product_name"]

            if it.get("product") and it.get("quantity") in (None, ""):
                bt_now = business_type or await asyncio.to_thread(_user_business_type, user_id)
                if normalize_business_type(bt_now) == "SERVICE":
                    it["quantity"] = 1

            val_result = validate(it)
            if not val_result["success"]:
                return {
                    "success": False,
                    "status": "need_information",
                    "intent": intent,
                    "missing_fields": val_result["missing_fields"],
                    "message": f"Sản phẩm thứ {idx + 1}: {val_result['message']}",
                }

            product_name = it.get("product")
            quantity_requested = it.get("quantity", 0)
            stock_payload: dict[str, Any] = {"product_name": product_name}
            if it.get("product_id"):
                stock_payload["product_id"] = it["product_id"]
            stock_call = await call_mcp_tool(
                "check_stock",
                {"payload": stock_payload, "user_id": user_id},
            )
            stock_result = normalize_mcp_result(stock_call)

            new_product_spec = None
            if not stock_result.get("success"):
                if stock_result.get("status") != "product_not_found":
                    stock_result.setdefault("intent", intent)
                    return stock_result
                found_bt = business_type or stock_result.get("business_type")
                prepared = prepare_new_product(FLOW_SALE, intent, user_id, product_name, it, found_bt)
                if "response" in prepared:
                    return prepared["response"]
                new_product_spec = prepared["spec"]
                new_products.append(new_product_spec)
                stock_result = {
                    "success": True,
                    "product_id": None,
                    "product_name": new_product_spec["product_name"],
                    "quantity": 0,
                    "unit_price": new_product_spec["unit_price"],
                    "default_unit": new_product_spec["default_unit"],
                    "product_type": new_product_spec["product_type"],
                    "business_type": found_bt,
                }

            product_name = stock_result.get("product_name") or product_name
            try:
                qty_requested = float(quantity_requested)
                qty_in_stock = float(stock_result.get("quantity", 0))
            except (TypeError, ValueError):
                qty_requested = 0.0
                qty_in_stock = 0.0

            if qty_requested <= 0:
                return {
                    "success": False,
                    "status": "need_information",
                    "intent": intent,
                    "missing_fields": ["quantity"],
                    "message": f"Số lượng bán của '{product_name}' phải lớn hơn 0.",
                }

            bt_norm = normalize_business_type(business_type or stock_result.get("business_type"))
            policy = get_sale_stock_policy(bt_norm, stock_result.get("product_type"))
            if policy == RAW_MATERIAL_BLOCKED:
                return {
                    "success": False,
                    "status": ERROR_CANNOT_SELL_RAW_MATERIAL,
                    "error_code": ERROR_CANNOT_SELL_RAW_MATERIAL,
                    "intent": intent,
                    "product_name": product_name,
                    "message": f"Sản phẩm '{product_name}' là nguyên liệu sản xuất (RAW_MATERIAL), không thể bán trực tiếp.",
                }

            product_unit = stock_result.get("default_unit")
            requested_unit = _resolve_unit_from_text(
                it.get("unit"), text, product_unit, stock_result.get("units")
            )
            if requested_unit and not it.get("unit"):
                it["unit"] = requested_unit
            if not new_product_spec and not requested_unit and policy != NO_INVENTORY:
                return {
                    "success": False,
                    "status": "need_information",
                    "intent": intent,
                    "missing_fields": ["unit"],
                    "product_name": product_name,
                    "message": f"Bạn chưa chọn đơn vị tính cho '{product_name}'.",
                }

            if (
                not new_product_spec
                and it.get("price") in (None, "")
                and it.get("unit_price") in (None, "")
                and it.get("total_price") in (None, "")
            ):
                special_price = unit_catalog_price(requested_unit, stock_result.get("units"))
                if special_price is not None:
                    it["price"] = float(special_price)
                    it["total_price"] = float(Decimal(str(qty_requested)) * special_price)

            converted = it if new_product_spec else to_product_unit(it, product_unit, stock_result.get("units"))
            if converted is None:
                return {
                    "success": False,
                    "status": "invalid_unit",
                    "error_code": ERROR_INVALID_UNIT,
                    "intent": intent,
                    "product_name": product_name,
                    "unit_requested": requested_unit,
                    "default_unit": product_unit,
                    "message": invalid_unit_message(product_name, requested_unit, product_unit, stock_result.get("units")),
                }
            it = converted
            qty_requested = float(it.get("quantity") or qty_requested)
            if not new_product_spec and product_unit:
                it["unit"] = product_unit

            unit_label = it.get("unit") or product_unit or ""
            pid = stock_result.get("product_id")
            prev_req_for_pid = requested_by_pid.get(pid, 0.0) if pid is not None else 0.0
            if pid is not None:
                requested_by_pid[pid] = prev_req_for_pid + qty_requested
            total_req_for_pid = requested_by_pid.get(pid, qty_requested) if pid is not None else qty_requested

            if policy == STRICT and total_req_for_pid > qty_in_stock:
                return {
                    "success": False,
                    "status": "out_of_stock",
                    "error_code": ERROR_INSUFFICIENT_STOCK,
                    "intent": intent,
                    "product_name": product_name,
                    "quantity_requested": total_req_for_pid,
                    "quantity_in_stock": qty_in_stock,
                    "message": (
                        f"Hàng không đủ! '{product_name}' còn {qty_in_stock:g} {unit_label}, "
                        f"bạn muốn bán tổng {total_req_for_pid:g} {unit_label}."
                    ),
                }

            # Với thành phẩm sản xuất theo đơn, trừ phần tồn có sẵn một lần cho mỗi product_id
            avail_left = max(qty_in_stock - prev_req_for_pid, 0.0)
            produce_qty = max(qty_requested - avail_left, 0.0)
            if policy == MADE_TO_ORDER and produce_qty > 0:
                if stock_result.get("bom"):
                    lines = stock_result["bom"]
                    for line in lines:
                        mat_stock_by_id[line["material_product_id"]] = line.get("quantity_in_stock", 0)
                    bom_pairs.append((produce_qty, lines))
                    made_labels.append(f"{produce_qty:g} {unit_label} {product_name}".replace("  ", " "))
                elif not new_product_spec:
                    return {
                        "success": False,
                        "status": "out_of_stock",
                        "error_code": ERROR_INSUFFICIENT_STOCK,
                        "intent": intent,
                        "product_name": product_name,
                        "quantity_requested": total_req_for_pid,
                        "quantity_in_stock": qty_in_stock,
                        "message": (
                            f"Hàng không đủ! '{product_name}' còn {qty_in_stock:g} {unit_label} "
                            f"và chưa khai báo định mức nguyên liệu để chế biến."
                        ),
                    }

            unit_price = it.get("unit_price") if it.get("unit_price") is not None else it.get("price")
            if unit_price is None and stock_result.get("unit_price"):
                unit_price = stock_result["unit_price"]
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
                    "product_name": product_name,
                    "message": f"Sản phẩm '{product_name}' chưa có giá bán hợp lệ (> 0đ).",
                }

            subtotal = order_total(it.get("total_price"), unit_price, qty_requested)
            if subtotal is None:
                subtotal = float(Decimal(str(qty_requested)) * Decimal(str(unit_price)))

            resolved_items.append({
                "product_id": pid,
                "product_name": product_name,
                "quantity": qty_requested,
                "unit": unit_label,
                "unit_price": float(unit_price),
                "subtotal": float(subtotal),
                **({"new_product": new_product_spec} if new_product_spec else {}),
            })

        all_material_needs = aggregate_material_needs(bom_pairs) if bom_pairs else []
        if all_material_needs:
            shortages = find_shortages(all_material_needs, mat_stock_by_id.get)
            if shortages:
                return {
                    "success": False,
                    "status": "insufficient_material",
                    "error_code": ERROR_INSUFFICIENT_MATERIAL,
                    "intent": intent,
                    "shortages": needs_to_json(shortages),
                    "message": shortage_message(shortages, ", ".join(made_labels)),
                }

        customer_name = entities.get("customer") or entities.get("customer_name")
        customer_id = entities.get("customer_id")
        is_new_customer = False
        if not customer_id and customer_name:
            try:
                found_id, found_name = await asyncio.to_thread(_lookup_customer, user_id, customer_name)
            except AmbiguousMatchError as amb:
                return {
                    "success": False,
                    "status": "need_information",
                    "intent": intent,
                    "missing_fields": ["customer"],
                    "candidates": amb.candidates,
                    "message": str(amb),
                }
            if found_id:
                customer_id, customer_name = found_id, found_name
            else:
                is_new_customer = True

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
                "message": "Khách mới trả một phần: khách đã trả bao nhiêu tiền?",
            }

        unpaid_val = (total_amount - amount_paid) if amount_paid is not None else (total_amount if is_unpaid else None)
        has_debt = (unpaid_val > 0) if (amount_paid is not None and unpaid_val is not None) else (is_unpaid or (unpaid_val is not None and unpaid_val > 0))
        if has_debt and not customer_id and not is_new_customer:
            return {
                "success": False,
                "status": "need_information",
                "intent": intent,
                "missing_fields": ["customer"],
                "message": "Đơn hàng bán chưa thanh toán đủ / ghi nợ cần có thông tin Khách hàng để ghi nợ.",
            }

        payload: dict[str, Any] = {
            "items": resolved_items,
            "total_amount": total_amount,
            "payment_status": entities.get("payment"),
            "date": entities.get("date"),
            "input_text": text,
        }
        if customer_id:
            payload["customer_id"] = customer_id
        if customer_name:
            payload["customer_name"] = customer_name
        if is_new_customer:
            payload[NEW_CUSTOMER_KEY] = True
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
            "action": "export_inventory",
            "new_product": new_products[0] if len(new_products) == 1 else None,
            "payload": payload,
            "new_customer": is_new_customer,
            "materials": needs_to_json(all_material_needs),
            "bom_missing": bom_missing_any,
            "message": (
                f"{new_customer_question(customer_name) if is_new_customer else ''}"
                f"{'Nếu đồng ý, hệ thống sẽ tạo khách hàng và ' if is_new_customer else 'Bạn có chắc muốn '}"
                f"{'bán nợ ' if has_debt else 'bán '}"
                f"{items_summary} (tổng {total_amount:,.0f}đ)?"
            ),
        }
