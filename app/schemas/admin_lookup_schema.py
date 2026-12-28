from typing import List

from pydantic import BaseModel, Field

from app.schemas.admin_user_schema import AdminUserListItem


class AdminLookupUserListResponse(BaseModel):
    items: List[AdminUserListItem] = Field(..., description="Người dùng khớp từ khóa (tối đa 10)")
    has_more: bool = Field(False, description="Còn kết quả khác, cần nhập từ khóa rõ hơn")
