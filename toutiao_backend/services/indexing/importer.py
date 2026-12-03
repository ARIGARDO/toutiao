"""Transactional JSON import entry over the existing News ORM and outbox."""
from datetime import datetime, timezone
import json
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import text
from crud.news import get_news_detail
from models.news import News
from services.rag.news_loader import publication_time
from .queue import source_write


class ImportNews(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    id: int = Field(gt=0, le=4294967295)
    title: str = Field(min_length=1, max_length=255)
    content: str = Field(min_length=1)
    category_id: int = Field(gt=0, le=4294967295)
    publish_time: datetime
    author: str | None = Field(default=None, max_length=50)

    @field_validator("title", "content")
    @classmethod
    def nonblank(cls, value):
        if len(value.encode("utf-8")) > 65535:
            raise ValueError("Source field exceeds MySQL TEXT byte capacity")
        if not value.strip():
            raise ValueError("Blank source field")
        return value


async def import_records(session, records, version, alias, *, reserved_legacy_ids=frozenset()):
    if not isinstance(records, list) or not 1 <= len(records) <= 1000:
        raise ValueError("Import batch must contain 1..1000 records")
    parsed = [ImportNews.model_validate_json(json.dumps(item)) for item in records]
    if len({item.id for item in parsed}) != len(parsed):
        raise ValueError("Duplicate import id")
    # This process writes UTC instants; MySQL must interpret its naive bound values as UTC.
    await session.execute(text("SET time_zone='+00:00'"))
    for item in parsed:
        if item.id in reserved_legacy_ids:
            raise ValueError("Historical source id cannot be reused by the normal import path")
        if await get_news_detail(session, item.id) is not None:
            raise ValueError("Import cannot overwrite an existing news record")
        values = item.model_dump()
        values["publish_time"] = publication_time(item.publish_time, "legacy_source_wall").replace(tzinfo=None)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        row = News(**values, views=0, created_at=now, updated_at=now)
        await source_write(session, row, version, alias)
    return len(parsed)
