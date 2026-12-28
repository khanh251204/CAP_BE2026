from datetime import datetime
from typing import List, Literal, Optional

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.configs.database import get_db
from app.configs.jwt import get_actor_user_id, require_store_owner
from app.services.store_member_service import StoreMemberService

Group = Literal["debt", "purchase", "expense", "product", "stock", "edit", "report"]


class PermissionGroupOut(BaseModel):
    key: Group
    title: str
    detail: str


class MemberOut(BaseModel):
    member_id: int
    full_name: str
    email: str
    status: Literal["PENDING", "ACTIVE"]
    granted_groups: List[Group]
    created_at: datetime


class InviteOut(BaseModel):
    code: str
    expires_at: datetime


class StoreOverview(BaseModel):
    store_name: str
    groups: List[PermissionGroupOut]
    members: List[MemberOut]
    invite: Optional[InviteOut] = None


class MemberUpdate(BaseModel):
    approve: bool = False
    granted_groups: Optional[List[Group]] = None


class JoinRequest(BaseModel):
    code: str = Field(..., pattern=r"^[0-9]{6}$")


class MembershipOut(BaseModel):
    store_name: str
    owner_name: str
    status: Literal["PENDING", "ACTIVE"]
    granted_titles: List[str]


class MembershipEnvelope(BaseModel):
    membership: Optional[MembershipOut] = None


# Phía chủ. Nhân viên không bao giờ vào được, kể cả khi được bật hết quyền
store_owner_router = APIRouter(prefix="/store", tags=["Store Members"])


@store_owner_router.get("/members", response_model=StoreOverview, summary="Nhân viên và mã mời đang dùng")
def list_members(db: Session = Depends(get_db), owner_id: int = Depends(require_store_owner)):
    return StoreMemberService.overview(db, owner_id)


@store_owner_router.post("/invites", response_model=StoreOverview, status_code=status.HTTP_201_CREATED, summary="Tạo mã mời, thay mã cũ")
def create_invite(db: Session = Depends(get_db), owner_id: int = Depends(require_store_owner)):
    StoreMemberService.create_invite(db, owner_id)
    return StoreMemberService.overview(db, owner_id)


@store_owner_router.delete("/invites", response_model=StoreOverview, summary="Hủy mã mời")
def cancel_invite(db: Session = Depends(get_db), owner_id: int = Depends(require_store_owner)):
    StoreMemberService.cancel_invite(db, owner_id)
    return StoreMemberService.overview(db, owner_id)


@store_owner_router.patch("/members/{member_id}", response_model=StoreOverview, summary="Duyệt, bật tắt quyền")
def update_member(member_id: int, body: MemberUpdate, db: Session = Depends(get_db), owner_id: int = Depends(require_store_owner)):
    StoreMemberService.update_member(db, owner_id, member_id, body.approve, body.granted_groups)
    return StoreMemberService.overview(db, owner_id)


@store_owner_router.delete("/members/{member_id}", response_model=StoreOverview, summary="Từ chối hoặc cho nghỉ")
def remove_member(member_id: int, db: Session = Depends(get_db), owner_id: int = Depends(require_store_owner)):
    StoreMemberService.remove_member(db, owner_id, member_id)
    return StoreMemberService.overview(db, owner_id)


# Phía nhân viên: luôn theo đúng người đăng nhập, không phải chủ sổ
membership_router = APIRouter(prefix="/users/me/membership", tags=["Store Members"])


@membership_router.get("", response_model=MembershipEnvelope, summary="Cửa hàng mình đang làm")
def get_membership(db: Session = Depends(get_db), user_id: int = Depends(get_actor_user_id)):
    return {"membership": StoreMemberService.membership(db, user_id)}


@membership_router.post("", response_model=MembershipEnvelope, status_code=status.HTTP_201_CREATED, summary="Nhập mã mời")
def join_store(body: JoinRequest, db: Session = Depends(get_db), user_id: int = Depends(get_actor_user_id)):
    return {"membership": StoreMemberService.join(db, user_id, body.code)}


@membership_router.delete("", status_code=status.HTTP_204_NO_CONTENT, summary="Rời cửa hàng, hoặc hủy yêu cầu")
def leave_store(db: Session = Depends(get_db), user_id: int = Depends(get_actor_user_id)):
    StoreMemberService.leave(db, user_id)
