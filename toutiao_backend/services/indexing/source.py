"""SQLAlchemy news access using DB timestamps as UTC instants, with scoped legacy mapping."""
from datetime import datetime, timezone
from types import SimpleNamespace
from crud.news import get_news_epoch_rows, scan_news
from services.rag.news_loader import project_news


class NewsSource:
    def __init__(self, session_factory, *, legacy_manifest=None):
        self.sessions = session_factory
        self.legacy = legacy_manifest or {}

    async def read(self, news_id):
        return (await self.read_many([news_id])).get(news_id)

    async def read_many(self, news_ids):
        async with self.sessions() as session:
            rows = await get_news_epoch_rows(session, news_ids)
        result = {}
        for row, epoch in rows:
            data = {key: getattr(row, key) for key in ("id", "title", "content", "category_id", "author")}
            instant = datetime.fromtimestamp(float(epoch), timezone.utc) if epoch is not None else None
            if str(row.id) in self.legacy:
                entry = self.legacy[str(row.id)]
                if entry["epoch"] != (float(epoch) if epoch is not None else None):
                    raise ValueError("Legacy publication time changed; explicit classification required")
                instant = instant.replace(tzinfo=None) if instant else None
                policy = "legacy_source_wall"
            else:
                policy = "database_instant"
            result[row.id] = project_news(SimpleNamespace(**data, publish_time=instant), timestamp_policy=policy)
        return result

    async def ids(self):
        ids = []
        after = 0
        async with self.sessions() as session:
            while True:
                rows = await scan_news(session, after_id=after, limit=100)
                if not rows:
                    break
                ids.extend(row.id for row in rows)
                after = rows[-1].id
        return ids

    async def snapshot(self):
        ids = await self.ids()
        result = {}
        for offset in range(0, len(ids), 100):
            documents = await self.read_many(ids[offset:offset + 100])
            result.update({key: doc.revision if doc else "absent" for key, doc in documents.items()})
        return result
