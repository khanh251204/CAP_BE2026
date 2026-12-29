# prompts/output.py

OUTPUT_FORMAT_AND_EXAMPLES = """
Return JSON only:
{
  "status": "success|error",
  "text": "string",
  "intent": "string",
  "type": "income|expense|none",
  "entities": {
    "product": "string|null",
    "new_product_name": "string|null",
    "price": "number|null",
    "total_price": "number|null",
    "quantity": "number|null",
    "unit": "string|null",
    "customer": "string|null",
    "supplier": "string|null",
    "date": "string|null",
    "payment": "string|null",
    "category": "string|null",
    "loai": "string|null (chỉ tra_cuu)",
    "thoi_gian": "string|null (chỉ tra_cuu)",
    "items": "null | [{\"product\":string,\"quantity\":number|null,\"unit\":string|null,\"price\":number|null,\"total_price\":number|null}] (chỉ khi câu có từ 2 mặt hàng trở lên)",
    "materials": "null | [{product,quantity,unit}] (chỉ khai_dinh_muc)"
  },
  "missing_fields": [],
  "message": "string|null"
}
"""