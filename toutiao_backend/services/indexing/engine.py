"""Shared CLI/Worker indexing operations, without product HTTP dependencies."""
import asyncio
from sqlalchemy import select
from sqlalchemy.dialects.mysql import insert
from models.index_task import IndexState, IndexControl, IndexTask
from .queue import enqueue


async def settle(operation):
    """Graceful cancellation drains in-flight side effects before releasing ownership."""
    task = asyncio.ensure_future(operation)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await task
        finally:
            raise


class Indexer:
    def __init__(self, source, queue, chunker, model, store):
        self.source, self.queue, self.chunker = source, queue, chunker
        self.model, self.store = model, store

    async def process_one(self):
        async with self.queue.mutex():
            return await settle(self._process_one())

    async def _process_one(self):
        await asyncio.to_thread(self.store.check_active)
        task = await self.queue.claim()
        if task is None:
            return False
        try:
            document = await self.source.read(task["news_id"])
            if document is None:
                await asyncio.to_thread(self.store.delete_news, task["news_id"])
                revision, points = "absent", 0
            else:
                chunks = await asyncio.to_thread(self.chunker.split, document)
                vectors = await self.model.infer([chunk.encoded_text for chunk in chunks])
                points = await asyncio.to_thread(self.store.write, document, chunks, vectors)
                if await self.source.read(task["news_id"]) != document:
                    raise RuntimeError("source_changed")
                actual = await asyncio.to_thread(self.store.count_news, document.news_id, document.revision)
                if actual != points:
                    raise RuntimeError("incomplete_write")
                await asyncio.to_thread(self.store.delete_news, document.news_id,
                                        except_revision=document.revision)
                revision = document.revision
            latest = await self.source.read(task["news_id"])
            if (latest.revision if latest else "absent") != revision:
                raise RuntimeError("source_changed")
            if not await self.queue.finish(task, revision, points):
                raise RuntimeError("lease_lost")
            return True
        except asyncio.CancelledError:
            raise
        except Exception as error:
            await self.queue.fail(task, type(error).__name__)
            raise

    async def reconcile(self):
        async with self.queue.mutex():
            return await settle(self._reconcile())

    async def _reconcile(self):
        await asyncio.to_thread(self.store.check_active)
        async with self.queue.sessions() as session:
            control = await session.get(IndexControl, self.queue.alias)
            if control.maintenance or control.active_version != self.store.collection:
                raise RuntimeError("Reconcile requires active version outside maintenance")
        current = await self.source.snapshot()
        async with self.queue.sessions.begin() as session:
            rows = (await session.execute(select(IndexState).where(
                IndexState.index_version == self.queue.version))).scalars().all()
            old = {row.news_id: row.source_revision for row in rows}
            changed = {key for key in current if current[key] != old.get(key)}
            changed.update(key for key in old if key not in current and old[key] != "absent")
            for news_id in sorted(changed):
                await enqueue(session, self.queue.version, news_id)
            return len(changed)

    async def rebuild(self):
        async with self.queue.mutex():
            async with self.queue.freeze_source_writes():
                return await settle(self._rebuild())

    async def _rebuild(self):
        async with self.queue.sessions.begin() as session:
            control = await session.get(IndexControl, self.queue.alias, with_for_update=True)
            if control.maintenance:
                raise RuntimeError("Maintenance already active")
            control.maintenance = True
        previous = None
        activation_attempted = False
        db_commit_started = False
        release_maintenance = True
        try:
            aliases = await asyncio.to_thread(self.store.client.get_aliases)
            previous = next((item.collection_name for item in aliases.aliases
                             if item.alias_name == self.store.alias), None)
            initial = await self.source.snapshot()
            await asyncio.to_thread(self.store.create)
            input_count, skipped, points = len(initial), 0, 0
            counts = {}
            for news_id in initial:
                document = await self.source.read(news_id)
                if document is None:
                    skipped += 1
                    counts[news_id] = 0
                    continue
                chunks = await asyncio.to_thread(self.chunker.split, document)
                vectors = await self.model.infer([chunk.encoded_text for chunk in chunks])
                points += await asyncio.to_thread(self.store.write, document, chunks, vectors)
                counts[news_id] = len(chunks)
                if await asyncio.to_thread(self.store.count_news, news_id, document.revision) != len(chunks):
                    raise RuntimeError("Incomplete rebuild")
            if await self.source.snapshot() != initial:
                raise RuntimeError("Source changed during rebuild")
            activation_attempted = True
            await asyncio.to_thread(self.store.activate)
            db_commit_started = True
            async with self.queue.sessions.begin() as session:
                control = await session.get(IndexControl, self.queue.alias, with_for_update=True)
                control.active_version = self.store.collection
                for news_id, revision in initial.items():
                    statement = insert(IndexState).values(
                        index_version=self.queue.version, news_id=news_id,
                        source_revision=revision, points=counts[news_id])
                    await session.execute(statement.on_duplicate_key_update(source_revision=revision,
                                                                            points=statement.inserted.points))
            return dict(input=input_count, skipped_empty=skipped, indexed=input_count-skipped, points=points)
        except BaseException:
            if db_commit_started:
                # Commit outcome may be unknown. Keep maintenance until explicit recovery.
                release_maintenance = False
                raise
            if activation_attempted:
                from qdrant_client import models
                operations = [models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=self.store.alias))]
                if previous:
                    operations.append(models.CreateAliasOperation(create_alias=models.CreateAlias(
                        collection_name=previous, alias_name=self.store.alias)))
                try:
                    await asyncio.to_thread(self.store.client.update_collection_aliases, operations)
                except BaseException:
                    release_maintenance = False
                    raise
            raise
        finally:
            if release_maintenance:
                async with self.queue.sessions.begin() as session:
                    control = await session.get(IndexControl, self.queue.alias, with_for_update=True)
                    control.maintenance = False


    async def recover_maintenance(self):
        async with self.queue.mutex():
            return await settle(self._recover_maintenance())

    async def _recover_maintenance(self):
        from qdrant_client import models
        async with self.queue.sessions() as session:
            control = await session.get(IndexControl, self.queue.alias)
            target = control.active_version
        aliases = await asyncio.to_thread(self.store.client.get_aliases)
        operations = []
        if any(item.alias_name == self.store.alias for item in aliases.aliases):
            operations.append(models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=self.store.alias)))
        if target:
            operations.append(models.CreateAliasOperation(create_alias=models.CreateAlias(
                collection_name=target, alias_name=self.store.alias)))
        if operations:
            await asyncio.to_thread(self.store.client.update_collection_aliases, operations)
        async with self.queue.sessions.begin() as session:
            control = await session.get(IndexControl, self.queue.alias, with_for_update=True)
            control.maintenance = False


    async def valid_points(self, points):
        """Return only points confirmed by current source revision AND completed state."""
        await asyncio.to_thread(self.store.check_active)
        points = [point for point in points if isinstance(point.payload, dict)
                  and type(point.payload.get("news_id")) is int and point.payload["news_id"] > 0
                  and isinstance(point.payload.get("source_revision"), str)
                  and len(point.payload["source_revision"]) == 64]
        ids = {point.payload["news_id"] for point in points}
        async with self.queue.sessions() as session:
            records = (await session.execute(select(IndexState).where(
                IndexState.index_version == self.queue.version,
                IndexState.news_id.in_(ids)))).scalars().all()
            states = {row.news_id: row.source_revision for row in records}
            tasks = (await session.execute(select(IndexTask).where(
                IndexTask.index_version == self.queue.version,
                IndexTask.news_id.in_(ids)))).scalars().all()
            pending = {row.news_id for row in tasks if row.state != "done"}
        documents = await self.source.read_many(sorted(ids))
        current = {key: document.revision if document else None for key, document in documents.items()}
        return [point for point in points
                if point.payload.get("index_version") == self.store.version
                and point.payload.get("pipeline_identity") == self.store.identity
                and point.payload["news_id"] not in pending
                and point.payload["news_id"] in states
                and current.get(point.payload["news_id"]) is not None
                and point.payload.get("source_revision") == states.get(point.payload["news_id"])
                and point.payload.get("source_revision") == current.get(point.payload["news_id"])]
