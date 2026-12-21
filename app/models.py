from __future__ import annotations

from typing import Optional
from pydantic import BaseModel, Field


class DirectUrlRequest(BaseModel):
    url: str
    kind: Optional[str] = None
    title: Optional[str] = None
    prize: Optional[str] = None
    hint: Optional[str] = None
    due_date: Optional[str] = None


class ToggleApplyRequest(BaseModel):
    applied: Optional[bool] = None
    create_ticket: bool = True


class ReportItemRequest(BaseModel):
    reason: str = Field(..., description="closed | auth_required | hidden | restore")


class TicketCreateRequest(BaseModel):
    radar_item_id: Optional[str] = None
    title: str
    prize: str = ""
    prize_value: int = 0
    src: str = "직접 등록"
    applied_date: Optional[str] = None
    announce_date: Optional[str] = None
    hint_memo: str = ""
    url: str = ""


class TicketUpdateRequest(BaseModel):
    title: Optional[str] = None
    prize: Optional[str] = None
    prize_value: Optional[int] = None
    announce_date: Optional[str] = None
    hint_memo: Optional[str] = None
    result: Optional[str] = None  # pending | won | lost
    is_received: Optional[bool] = None


class SourceToggleRequest(BaseModel):
    enabled: bool


class CustomBlogRequest(BaseModel):
    blog_id: str
    name: str


class ScanTriggerRequest(BaseModel):
    track: str = "all"  # all | prize_survey | experience | public_rss | search | community | cleanup
    notify_telegram: bool = False
