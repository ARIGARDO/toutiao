"""Opt-in synthetic MySQL/Qdrant and real local-model evidence lifecycle."""
import asyncio
import os
import unittest
from datetime import datetime
from pathlib import Path
from uuid import uuid4
from unittest.mock import patch, AsyncMock
from types import SimpleNamespace
import pymysql
from dotenv import dotenv_values
from sqlalchemy import update
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from qdrant_client import models
from config.db_conf import async_engine
from models.news import Base, Category, News
from models.index_task import IndexBase
from services.rag.local_models import LocalModel
from services.rag.chunking import Chunker
from services.rag.vector_store import VectorStore
from services.rag.retrieval import SearchBranches, RetrievalService
from services.rag.search import SearchCoordinator
from services.rag.query_analysis import Rewrite
from services.indexing.source import NewsSource
from services.indexing.queue import TaskQueue
from services.indexing.engine import Indexer

ROOT=Path(__file__).resolve().parents[2]


@unittest.skipUnless(os.getenv('S03_MYSQL_TESTS') == '1', 'explicit isolated service test required')
class EvidenceLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_models_synthetic_corpus_and_stale_revisions(self):
        name='s03_test_'+uuid4().hex[:12]
        credentials=dotenv_values(ROOT/'.env')
        connection=pymysql.connect(host='127.0.0.1',port=3306,user='root',
                                   password=credentials['MYSQL_ROOT_PASSWORD'],autocommit=True)
        with connection.cursor() as cursor:
            cursor.execute(f'CREATE DATABASE {name} CHARACTER SET utf8mb4')
        engine=create_async_engine(async_engine.url.set(database=name,username='root',
            password=credentials['MYSQL_ROOT_PASSWORD']),connect_args={'init_command':"SET time_zone='+00:00'"})
        sessions=async_sessionmaker(engine,expire_on_commit=False)
        store=VectorStore('http://127.0.0.1:16333','v1',identity='s03-synthetic',alias=name)
        embedding=LocalModel(ROOT/'.runtime/s01-models/bge-large-zh-v1.5',device='cpu')
        reranker=LocalModel(ROOT/'.runtime/s01-models/bge-reranker-base',kind='reranker',device='cpu')
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
                await conn.run_sync(IndexBase.metadata.create_all)
            async with sessions.begin() as session:
                session.add(Category(id=1,name='自编分类'))
                await session.flush()
                session.add_all([
                    News(id=1,title='星海科技A123',content=('星海科技2023年发生芯片事件。A123型号发布。' * 60),
                         author='来源甲',category_id=1,publish_time=datetime(2024,1,1),views=7),
                    News(id=2,title='星海科技A123',content=('星海科技2023年发生芯片事件。A123型号发布。' * 60),
                         author='来源乙',category_id=1,publish_time=datetime(2023,1,1),views=9),
                    News(id=3,title='另一个产品',content='自行车维修与轮胎。',author='来源丙',
                         category_id=1,publish_time=datetime(2025,1,1),views=2)])
            source=NewsSource(sessions)
            queue=TaskQueue(sessions,store.collection,name)
            await queue.initialize()
            chunker=Chunker(await asyncio.to_thread(lambda:embedding.tokenizer))
            indexer=Indexer(source,queue,chunker,embedding,store)
            built=await indexer.rebuild()
            self.assertGreater(built['points'],3)
            service=RetrievalService(SearchBranches(store,embedding),indexer,reranker)
            for mode in ('dense','bm25','hybrid','hybrid_rerank'):
                result=await service.search('星海科技 A123',mode=mode)
                self.assertEqual(result['status'],'ok',mode)
                self.assertTrue(result['evidence'])
                self.assertLessEqual(len(result['evidence']),5)
            coordinator=SearchCoordinator(service)
            now=datetime.fromisoformat('2026-12-02T15:00:00+08:00')
            for mode in ('dense', 'bm25', 'hybrid_rerank'):
                dated=await coordinator.search('2023年发布的星海科技 A123',now=now,mode=mode)
                self.assertTrue(dated['evidence'])
                self.assertTrue(all(p['payload']['news_id']==2 for p in dated['evidence']))
            event=await coordinator.search('2023年发生的星海科技 A123事件',now=now,mode='bm25')
            self.assertIn(1,{p['payload']['news_id'] for p in event['evidence']})
            missing='QZZ99NONEXISTENT'
            manager=SimpleNamespace(structured=AsyncMock(return_value=SimpleNamespace(
                structured=Rewrite(query=missing+' 虚构词项'))))
            coordinator.manager=manager
            empty=await coordinator.search(missing,now=now,mode='bm25',rewrite=True)
            self.assertEqual(empty['status'],'no_evidence')
            self.assertEqual(empty['retrieval_count'],2)
            with patch.object(store.client,'scroll',side_effect=RuntimeError('qdrant down')):
                unavailable=await coordinator.search('2023年发布的新闻',now=now)
            self.assertEqual(unavailable['status'],'service_error')
            coordinator.manager=None
            # Out-of-band revision changes cannot appear, even before reconciliation.
            async with sessions.begin() as session:
                await session.execute(update(News).where(News.id==1).values(content='已修改正文'))
            stale=await service.search('星海科技 A123',mode='bm25')
            self.assertNotIn(1,{p['payload']['news_id'] for p in stale['evidence']})
            await queue.retry(2)
            pending=await service.search('星海科技 A123',mode='bm25')
            self.assertNotIn(2,{p['payload']['news_id'] for p in pending['evidence']})
            self.assertTrue(await indexer.process_one())
            async with sessions.begin() as session:
                await session.delete(await session.get(News,1))
            deleted=await service.search('星海科技 A123',mode='bm25')
            self.assertNotIn(1,{p['payload']['news_id'] for p in deleted['evidence']})
            # A candidate changed between reranking and return must be rechecked.
            original_validate = indexer.valid_points
            calls = 0
            async def change_after_first_check(points):
                nonlocal calls
                calls += 1
                valid = await original_validate(points)
                if calls == 1:
                    async with sessions.begin() as session:
                        await session.execute(update(News).where(News.id==2).values(content='正文已经改变'))
                return valid
            with patch.object(indexer, 'valid_points', side_effect=change_after_first_check):
                changed=await service.search('星海科技 A123',mode='bm25')
            self.assertEqual(changed['evidence'], [])
            self.assertEqual(calls, 2)
            # Alias replacement after initial validation fails closed before return.
            other=VectorStore('http://127.0.0.1:16333','v2',identity='s03-other',alias=name)
            try:
                other.create()
                calls = 0
                async def switch_after_first_check(points):
                    nonlocal calls
                    calls += 1
                    valid = await original_validate(points)
                    if calls == 1:
                        await asyncio.to_thread(other.activate)
                    return valid
                with patch.object(indexer, 'valid_points', side_effect=switch_after_first_check):
                    with self.assertRaises(ValueError):
                        await service.search('星海科技 A123',mode='bm25')
                self.assertEqual(calls, 2)
            finally:
                store.activate()
                if other.client.collection_exists(other.collection):
                    other.client.delete_collection(other.collection)
                other.close()
            async with sessions() as session:
                self.assertEqual((await session.get(News,2)).views,9)
        finally:
            await asyncio.to_thread(embedding.close)
            await asyncio.to_thread(reranker.close)
            aliases=store.client.get_aliases().aliases
            if any(x.alias_name==name for x in aliases):
                store.client.update_collection_aliases([models.DeleteAliasOperation(
                    delete_alias=models.DeleteAlias(alias_name=name))])
            if store.client.collection_exists(store.collection):
                store.client.delete_collection(store.collection)
            store.close()
            await engine.dispose()
            with connection.cursor() as cursor:
                cursor.execute(f'DROP DATABASE {name}')
            connection.close()
