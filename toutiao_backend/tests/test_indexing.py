"""Opt-in end-to-end MySQL/Qdrant test, isolated schema and random alias only."""
import os
os.environ["APP_DEBUG"] = "False"
import asyncio
from datetime import datetime, timedelta
from pathlib import Path
import unittest
import time
import sys
import subprocess
from uuid import uuid4
from unittest.mock import patch
from types import SimpleNamespace
from contextlib import asynccontextmanager
import pymysql
from dotenv import dotenv_values
from sqlalchemy import select, text, func, update
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from config.db_conf import async_engine
from models.news import Base, Category, News
from models.index_task import IndexBase, IndexTask, IndexState, IndexControl
from services.rag.local_models import LocalModel
from services.rag.chunking import Chunker
from services.rag.vector_store import VectorStore
from services.indexing.source import NewsSource
from services.indexing.queue import TaskQueue, source_write, enqueue, utcnow
from services.indexing.engine import Indexer
from services.indexing.importer import import_records

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(os.getenv("S02_MYSQL_TESTS") == "1", "explicit isolated service test required")
class IndexingTests(unittest.IsolatedAsyncioTestCase):
    async def test_full_lifecycle_and_recovery(self):
        name = "s02_test_" + uuid4().hex[:12]
        credentials = dotenv_values(ROOT / ".env")
        connection = pymysql.connect(host="127.0.0.1", port=3306, user="root",
                                     password=credentials["MYSQL_ROOT_PASSWORD"], autocommit=True)
        with connection.cursor() as cursor:
            cursor.execute(f"CREATE DATABASE {name} CHARACTER SET utf8mb4")
        engine = create_async_engine(async_engine.url.set(database=name, username="root",
                                    password=credentials["MYSQL_ROOT_PASSWORD"]), echo=False,
                                    connect_args={"init_command": "SET time_zone='+00:00'"})
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        alias = name
        store = VectorStore("http://127.0.0.1:16333", "v1", identity="test-v1", alias=alias)
        model = LocalModel(ROOT / ".runtime/s01-models/bge-large-zh-v1.5", device="cpu")
        collections = []
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
                await conn.run_sync(IndexBase.metadata.create_all)
            async with sessions.begin() as session:
                session.add(Category(id=1, name="人工分类"))
                await session.flush()
                session.add_all([
                    News(id=1, title="甲公司A123", content="甲公司2025年修订。" * 120,
                         category_id=1, publish_time=datetime(2024, 1, 1, 8), views=7),
                    News(id=2, title="空新闻", content=" ", category_id=1,
                         publish_time=datetime(2024, 1, 1), views=9)
                ])
            source = NewsSource(sessions)
            queue = TaskQueue(sessions, store.collection, alias, lease_seconds=30)
            await queue.initialize()
            chunker = Chunker(await asyncio.to_thread(lambda: model.tokenizer))
            worker = Indexer(source, queue, chunker, model, store)
            collections.append(store.collection)
            # The read table lock must block a direct SQL writer on another connection.
            async with queue.freeze_source_writes():
                async def direct_write():
                    async with engine.begin() as connection:
                        await connection.execute(update(News).where(News.id == 1).values(views=8))
                blocked_writer = asyncio.create_task(direct_write())
                await asyncio.sleep(0.15)
                self.assertFalse(blocked_writer.done())
                blocked_writer.cancel()
                with self.assertRaises(asyncio.CancelledError):
                    await blocked_writer
            async with sessions() as session:
                self.assertEqual(await session.scalar(select(News.views).where(News.id == 1)), 7)
            built = await worker.rebuild()
            self.assertEqual(built["input"], 2)
            self.assertEqual(built["skipped_empty"], 1)
            self.assertEqual(built["points"], 5)
            self.assertEqual(await worker.reconcile(), 0)
            async with sessions() as session:
                self.assertEqual(await session.scalar(select(News.views).where(News.id == 1)), 7)
                self.assertEqual(await session.scalar(select(func.count()).select_from(IndexTask).where(IndexTask.state != "done")), 0)
            candidates = store.client.query_points(store.collection, query=[1.] + [0.] * 1023, limit=100).points
            self.assertGreater(len(await worker.valid_points(candidates)), 0)
            for revision in (None, "", "0" * 64):
                payload = dict(news_id=999999, index_version=store.version,
                               pipeline_identity=store.identity, source_revision=revision)
                self.assertEqual(await worker.valid_points([SimpleNamespace(payload=payload)]), [])
            async with sessions() as session:
                row = await session.get(News, 1)
                row.title = "旧写入方"
                with self.assertRaises(ValueError):
                    await source_write(session, row, "obsolete_version", alias)
                await session.rollback()
            async with sessions.begin() as session:
                control = await session.get(IndexControl, alias)
                control.maintenance = True
            async with sessions() as session:
                row = await session.get(News, 1)
                with self.assertRaises(RuntimeError):
                    await source_write(session, row, store.collection, alias)
                await session.rollback()
            async with sessions.begin() as session:
                (await session.get(IndexControl, alias)).maintenance = False
            await queue.retry(1)
            self.assertEqual(await worker.valid_points(candidates), [])
            self.assertTrue(await worker.process_one())
            imported = [dict(id=3, title="隔离导入", content="自编新增新闻", category_id=1,
                             publish_time="2024-01-01T08:00:00+08:00")]
            async with sessions() as session:
                with self.assertRaises(ValueError):
                    await import_records(session, imported, store.collection, alias, reserved_legacy_ids={3})
                await session.rollback()
            async with sessions.begin() as session:
                self.assertEqual(await import_records(session, imported, store.collection, alias), 1)
            self.assertTrue(await worker.process_one())
            self.assertEqual((await source.read(3)).publish_time.hour, 0)
            async with sessions() as session:
                created, updated = (await session.execute(select(
                    func.unix_timestamp(News.created_at), func.unix_timestamp(News.updated_at)
                ).where(News.id == 3))).one()
                self.assertLess(abs(float(created) - time.time()), 10)
                self.assertLess(abs(float(updated) - time.time()), 10)
            async with sessions() as session:
                with self.assertRaises(ValueError):
                    await import_records(session, imported, store.collection, alias)
                await session.rollback()
            # Caller rollback must roll back both source change and event.
            async with sessions() as session:
                row = await session.get(News, 1)
                row.title = "回滚标题"
                await source_write(session, row, store.collection, alias)
                await session.rollback()
            async with sessions() as session:
                self.assertEqual(await session.scalar(select(News.title).where(News.id == 1)), "甲公司A123")
                self.assertEqual(await session.scalar(select(func.count()).select_from(IndexTask).where(IndexTask.state != "done")), 0)
            async with sessions.begin() as session:
                row = await session.get(News, 1)
                row.content = "甲公司2025年修订。" * 60
                await source_write(session, row, store.collection, alias)
            self.assertTrue(await worker.process_one())
            newer = await source.read(1)
            expected = len(chunker.split(newer))
            self.assertEqual(expected, 3)
            self.assertEqual(store.count_news(1), expected)
            for _ in range(3):
                await queue.retry(1)
                self.assertTrue(await worker.process_one())
                self.assertEqual(store.count_news(1), expected)
            # Kill an independent worker immediately after a confirmed Qdrant write.
            await queue.retry(1)
            child_code = """
import asyncio, os
from pathlib import Path
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from services.rag.local_models import LocalModel
from services.rag.chunking import Chunker
from services.rag.vector_store import VectorStore
from services.indexing.source import NewsSource
from services.indexing.queue import TaskQueue
from services.indexing.engine import Indexer

async def main():
    engine = create_async_engine(os.environ['S02_TEST_DB_URL'])
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    store = VectorStore('http://127.0.0.1:16333', 'v1', identity='test-v1', alias=os.environ['S02_TEST_ALIAS'])
    model = LocalModel(Path(os.environ['S02_TEST_MODEL']), device='cpu')
    queue = TaskQueue(sessions, store.collection, store.alias, lease_seconds=30)
    worker = Indexer(NewsSource(sessions), queue, Chunker(model.tokenizer), model, store)
    original = store.write
    def write_then_crash(*args):
        original(*args)
        os._exit(73)
    store.write = write_then_crash
    await worker.process_one()
asyncio.run(main())
"""
            child_env = {**os.environ,
                         "S02_TEST_DB_URL": engine.url.render_as_string(hide_password=False),
                         "S02_TEST_ALIAS": alias,
                         "S02_TEST_MODEL": str(ROOT / ".runtime/s01-models/bge-large-zh-v1.5"),
                         "HF_HUB_OFFLINE": "1"}
            process = await asyncio.create_subprocess_exec(
                sys.executable, "-c", child_code, env=child_env,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self.assertEqual(await asyncio.wait_for(process.wait(), timeout=60), 73)
            async with sessions.begin() as session:
                crashed = await session.get(IndexTask, (store.collection, 1))
                self.assertEqual(crashed.state, "leased")
                crashed.lease_until = utcnow() - timedelta(seconds=1)
            self.assertTrue(await worker.process_one())
            self.assertEqual(store.count_news(1), expected)
            # Qdrant upsert failure must not mark the task complete.
            await queue.retry(1)
            with patch.object(store, "write", side_effect=RuntimeError("injected upsert failure")):
                with self.assertRaises(RuntimeError):
                    await worker.process_one()
            async with sessions.begin() as session:
                failed = await session.get(IndexTask, (store.collection, 1))
                self.assertEqual(failed.state, "pending")
                failed.available_at = utcnow()
            self.assertTrue(await worker.process_one())
            self.assertEqual(store.count_news(1), expected)
            # Failure after upstream ACK must remain non-complete and recover idempotently.
            await queue.retry(1)
            with patch.object(store, "delete_news", side_effect=RuntimeError("injected after ACK")):
                with self.assertRaises(RuntimeError):
                    await worker.process_one()
            async with sessions.begin() as session:
                task = await session.get(IndexTask, (store.collection, 1))
                self.assertEqual(task.state, "pending")
                task.available_at = utcnow()
            self.assertTrue(await worker.process_one())
            self.assertEqual(store.count_news(1), expected)
            # Retry budget is finite; exhausted tasks require explicit retry.
            await queue.retry(1)
            for attempt in range(4):
                task = await queue.claim()
                self.assertEqual(task["attempts"], attempt + 1)
                lower = utcnow()
                await queue.fail(task, "injected")
                upper = utcnow()
                async with sessions.begin() as session:
                    row = await session.get(IndexTask, (store.collection, 1))
                    self.assertEqual(row.error_code, "injected")
                    if attempt < 3:
                        delay = (5, 15, 45)[attempt]
                        self.assertLessEqual(lower + timedelta(seconds=delay), row.available_at)
                        self.assertLessEqual(row.available_at, upper + timedelta(seconds=delay))
                    row.available_at = utcnow()
            async with sessions() as session:
                self.assertEqual((await session.get(IndexTask, (store.collection, 1))).state, "failed")
            self.assertIsNone(await queue.claim())
            # Abandoned lease is reclaimed and fenced.
            await queue.retry(1)
            first = await queue.claim()
            async with sessions.begin() as session:
                row = await session.get(IndexTask, (store.collection, 1))
                row.lease_until = utcnow() - timedelta(seconds=1)
            second = await queue.claim()
            self.assertNotEqual(first["token"], second["token"])
            self.assertFalse(await queue.finish(first, newer.revision, expected))
            await queue.fail(second, "synthetic")
            await queue.retry(1)
            self.assertTrue(await worker.process_one())
            # Out-of-band SQL changes and hard deletion are discovered by reconciliation.
            async with sessions.begin() as session:
                await session.execute(update(News).where(News.id == 1).values(content="直接SQL修改"))
            self.assertEqual(await worker.reconcile(), 1)
            self.assertTrue(await worker.process_one())
            self.assertEqual(store.count_news(1), 1)
            async with sessions.begin() as session:
                row = await session.get(News, 1)
                await source_write(session, row, store.collection, alias, delete=True)
            self.assertTrue(await worker.process_one())
            self.assertEqual(store.count_news(1), 0)
            self.assertEqual(await worker.valid_points(candidates), [])
            # Direct SQL insert and delete bypass outbox and must be found by reconciliation.
            async with engine.begin() as db_connection:
                await db_connection.execute(text("INSERT INTO news (id,title,content,category_id,views,publish_time,created_at,updated_at) VALUES (4,'自编对账','新增自编内容',1,0,'2024-01-01 00:00:00',UTC_TIMESTAMP(),UTC_TIMESTAMP())"))
            self.assertEqual(await worker.reconcile(), 1)
            self.assertTrue(await worker.process_one())
            self.assertEqual(store.count_news(4), 1)
            async with engine.begin() as db_connection:
                await db_connection.execute(text("DELETE FROM news WHERE id=4"))
            self.assertEqual(await worker.reconcile(), 1)
            self.assertTrue(await worker.process_one())
            self.assertEqual(store.count_news(4), 0)
            # Failed replacement cannot displace the current alias.
            replacement = VectorStore("http://127.0.0.1:16333", "v2", identity="test-v2", alias=alias)
            collections.append(replacement.collection)
            try:
                replacement_worker = Indexer(source, TaskQueue(sessions, replacement.collection, alias),
                                            chunker, model, replacement)
                # A direct SQL write during actual rebuild must wait behind the source read lock.
                original_infer = model.infer
                lock_observed = []
                async def infer_with_direct_writer(inputs):
                    async def direct_write_during_rebuild():
                        async with engine.begin() as connection:
                            await connection.execute(update(News).where(News.id == 3).values(views=55))
                    writer = asyncio.create_task(direct_write_during_rebuild())
                    await asyncio.sleep(0.15)
                    lock_observed.append(not writer.done())
                    writer.cancel()
                    try:
                        await writer
                    except asyncio.CancelledError:
                        pass
                    return await original_infer(inputs)
                with patch.object(model, "infer", side_effect=infer_with_direct_writer), patch.object(
                        replacement, "activate", side_effect=RuntimeError("injected switch failure")):
                    with self.assertRaises(RuntimeError):
                        await replacement_worker.rebuild()
                self.assertTrue(lock_observed and all(lock_observed))
                if replacement.client.collection_exists(replacement.collection):
                    replacement.client.delete_collection(replacement.collection)
                with patch.object(replacement, "activate", side_effect=RuntimeError("injected switch failure")):
                    with self.assertRaises(RuntimeError):
                        await replacement_worker.rebuild()
                store.check_active()
                # Alias switched but reply lost: compensation must restore the old target.
                original_activate = replacement.activate
                def switch_then_fail():
                    original_activate()
                    raise RuntimeError("lost ACK after switch")
                with patch.object(replacement, "activate", side_effect=switch_then_fail):
                    # A fresh physical name is required for this second rebuild.
                    replacement.client.delete_collection(replacement.collection)
                    with self.assertRaises(RuntimeError):
                        await replacement_worker.rebuild()
                store.check_active()
                with patch.object(replacement.client, "get_aliases", side_effect=RuntimeError("first I/O failed")):
                    with self.assertRaises(RuntimeError):
                        await replacement_worker.rebuild()
                async with sessions.begin() as session:
                    control = await session.get(IndexControl, alias)
                    self.assertFalse(control.maintenance)
                    control.maintenance = True
                await worker.recover_maintenance()
                store.check_active()
                # Simulate successful MySQL commit with lost acknowledgement.
                if replacement.client.collection_exists(replacement.collection):
                    replacement.client.delete_collection(replacement.collection)
                original_begin = sessions.begin
                begin_calls = 0
                @asynccontextmanager
                async def commit_ack_lost():
                    nonlocal begin_calls
                    begin_calls += 1
                    current = begin_calls
                    async with original_begin() as session:
                        yield session
                    if current == 2:
                        raise RuntimeError("commit ACK lost")
                with patch.object(sessions, "begin", side_effect=commit_ack_lost):
                    with self.assertRaises(RuntimeError):
                        await replacement_worker.rebuild()
                async with sessions() as session:
                    control = await session.get(IndexControl, alias)
                    self.assertTrue(control.maintenance)
                    self.assertEqual(control.active_version, replacement.collection)
                await replacement_worker.recover_maintenance()
                replacement.check_active()
                # Switch back to continue checks on the original index.
                async with sessions.begin() as session:
                    (await session.get(IndexControl, alias)).active_version = store.collection
                await worker.recover_maintenance()
                store.check_active()
                async with sessions() as session:
                    self.assertFalse((await session.get(IndexControl, alias)).maintenance)
            finally:
                replacement.close()
        finally:
            await asyncio.to_thread(model.close)
            try:
                from qdrant_client import models
                store.client.update_collection_aliases([models.DeleteAliasOperation(
                    delete_alias=models.DeleteAlias(alias_name=alias))])
                for collection in collections:
                    if store.client.collection_exists(collection):
                        store.client.delete_collection(collection)
            finally:
                store.close()
                await engine.dispose()
                with connection.cursor() as cursor:
                    assert name.startswith("s02_test_")
                    cursor.execute(f"DROP DATABASE {name}")
                connection.close()
