from typing import List, Optional

from pydantic import BaseModel, Field


class MobileThemeConfig(BaseModel):
    default_theme: str
    enabled_themes: List[str]


class MobileThemeConfigResponse(BaseModel):
    success: bool = True
    data: MobileThemeConfig


class MobileThemeUpdateRequest(BaseModel):
    default_theme: str = Field(..., max_length=32)
    enabled_themes: List[str] = Field(..., max_length=32)


class MobileThemeItem(BaseModel):
    code: str
    label: str
    color: str
    enabled: bool


class AdminMobileTheme(BaseModel):
    default_theme: str
    themes: List[MobileThemeItem]
    updated_at: Optional[str] = None
    updated_by: Optional[int] = None


class AdminMobileThemeResponse(BaseModel):
    success: bool = True
    data: AdminMobileTheme
