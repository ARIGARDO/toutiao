"""
history

author:Arigardo
2026/10/10
"""
from datetime import datetime

from pydantic import BaseModel, Field, ConfigDict

from schemas.news import NewsItemBase


class HistoryAddRequest(BaseModel):
    news_id: int = Field(..., alias="newsId")

# 浏览历史表中的新闻项响应
class HistoryNewsItemResponse(NewsItemBase):
    history_id: int = Field(..., alias="historyId")
    view_time: datetime = Field(alias="viewTime")

    model_config = ConfigDict(
        populate_by_name=True,
        from_attributes=True
    )

# 历史列表接口响应模型类
class HistoryListResponse(BaseModel):
    list: list[HistoryNewsItemResponse]
    total: int
    has_more: bool = Field(alias="hasMore")

    model_config = ConfigDict(
        populate_by_name=True,
        from_attributes=True
    )

