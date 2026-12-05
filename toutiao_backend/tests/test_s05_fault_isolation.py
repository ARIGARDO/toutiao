"""C63 deterministic method-injection probes; no production services touched."""
import asyncio
import json
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import httpx
from fastapi import FastAPI
from config.db_conf import get_db
from routers.news import router as news_router
from services.chat.execution import ChatExecution
from services.chat.limits import AdmissionRejected, ChatLimiter
from services.chat.streaming import stream_answer
from services.rag.search import SearchCoordinator
from tests.test_chat_execution import Requests, Limiter


class FaultIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def assert_news_available(self):
        app=FastAPI(); app.include_router(news_router)
        async def db(): yield object()
        app.dependency_overrides[get_db]=db
        with patch('routers.news.news_cache.get_categories',new=AsyncMock(return_value=[{'id':1,'name':'合成'}])):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                response=await client.get('/api/news/categories')
        self.assertEqual(response.status_code,200)
        self.assertEqual(response.json()['data'][0]['id'],1)

    async def test_qdrant_failure_is_not_empty_result_news_remains_available(self):
        retrieval=SimpleNamespace(search=AsyncMock(side_effect=ConnectionError('synthetic qdrant outage')))
        coordinator=SearchCoordinator(retrieval)
        coordinator.coverage=AsyncMock(return_value=(None,None))
        result=await coordinator.search('新闻报道',now=datetime.now(timezone.utc))
        self.assertEqual(result['status'],'service_error')
        self.assertEqual(result['reason'],'retrieval_unavailable')
        await self.assert_news_available()

    async def test_redis_fault_fails_closed_news_remains_available(self):
        limiter=ChatLimiter(SimpleNamespace(eval=AsyncMock(side_effect=ConnectionError('synthetic redis outage'))))
        with self.assertRaises(AdmissionRejected) as error:
            await limiter.acquire(1,'synthetic-key-001')
        self.assertEqual(error.exception.code,'limiter_unavailable')
        await self.assert_news_available()

    async def test_timeout_and_midstream_failure_do_not_create_success(self):
        rows=Requests(); limiter=Limiter()
        async def timeout(_): await asyncio.sleep(10)
        with self.assertRaises(TimeoutError):
            await ChatExecution(rows,limiter,deadline=1,heartbeat_interval=1).run(1,'c','timeout',{},timeout)
        self.assertEqual(rows.rows['timeout'],'interrupted')
        self.assertEqual(limiter.released,1)
        class FakeExecution:
            requests=SimpleNamespace(append_partial=AsyncMock())
            async def run(self,user,conversation,key,payload,operation):
                return await operation('request')
        class FakeService:
            async def answer(self,*args,on_delta,**kwargs):
                await on_delta('合成片段')
                raise ConnectionError('synthetic upstream error')
        from services.chat.guard import RequestGuard,guard_scope
        class GuardedExecution(FakeExecution):
            async def run(self,user,conversation,key,payload,operation):
                with guard_scope(RequestGuard('request')):
                    return await super().run(user,conversation,key,payload,operation)
        frames=[frame.decode() async for frame in stream_answer(GuardedExecution(),FakeService(),user_id=1,
            authorization='synthetic',conversation_id='c',key='x'*16,payload={'request':{}})]
        self.assertTrue(any('event: delta' in frame for frame in frames))
        self.assertTrue(any('event: error' in frame and 'service_error' in frame for frame in frames))
        self.assertFalse(any('event: done' in frame for frame in frames))
        await self.assert_news_available()


@unittest.skipUnless(__import__('os').getenv('S05_MYSQL_TESTS')=='1','isolated MySQL required')
class RealDatabaseFaultIsolationTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_news_endpoints_remain_available_during_injected_ai_faults(self):
        import os
        from pathlib import Path
        from uuid import uuid4
        from datetime import datetime
        import pymysql
        from dotenv import dotenv_values
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
        from models.users import Base as UserBase, User
        from models.news import Base as NewsBase, News, Category
        from models.chat_request import ChatRequestState
        from sqlalchemy import select
        from config.db_conf import async_engine
        from routers.ai_v1 import router as ai_router, ai_user
        from services.chat.requests import RequestStore
        from services.conversations.store import ConversationStore
        root=Path(__file__).resolve().parents[2]
        config=dotenv_values(root/'.env'); name='s05_fault_'+uuid4().hex[:12]
        connection=pymysql.connect(host='127.0.0.1',port=3306,user='root',
            password=config['MYSQL_ROOT_PASSWORD'],autocommit=True)
        with connection.cursor() as cursor: cursor.execute(f'CREATE DATABASE {name} CHARACTER SET utf8mb4')
        engine=create_async_engine(async_engine.url.set(database=name,username='root',password=config['MYSQL_ROOT_PASSWORD']))
        sessions=async_sessionmaker(engine,expire_on_commit=False)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(UserBase.metadata.create_all)
                await conn.run_sync(NewsBase.metadata.create_all)
            async with sessions.begin() as session:
                session.add(User(id=1,username='synthetic-fault',password='x',phone='1'))
                session.add(Category(id=1,name='合成分类'))
                await session.flush()
                session.add(News(id=1,title='合成标题',content='合成正文',category_id=1,views=0,publish_time=datetime(2025,1,1)))
            conversation=await ConversationStore(sessions).create(1,'测试','fake')
            app=FastAPI(); app.include_router(news_router); app.include_router(ai_router)
            async def db():
                async with sessions() as session: yield session
            app.dependency_overrides[get_db]=db
            app.dependency_overrides[ai_user]=lambda: User(id=1)
            requests=RequestStore(sessions)
            retrieval=SimpleNamespace(search=AsyncMock(side_effect=ConnectionError('synthetic qdrant')))
            coordinator=SearchCoordinator(retrieval)
            coordinator.coverage=AsyncMock(return_value=(None,None))
            class Service:
                async def answer(self,auth,conversation,body,*,request_id,on_delta):
                    question=body['question']
                    if question=='合成Qdrant故障':
                        return await coordinator.search('新闻报道',now=datetime.now(timezone.utc))
                    if question=='合成超时': raise TimeoutError('synthetic')
                    if question=='合成中途错误':
                        await on_delta('合成片段'); raise ConnectionError('synthetic')
            broken=ChatLimiter(SimpleNamespace(eval=AsyncMock(side_effect=ConnectionError('synthetic'))))
            modes=[('redis','合成Redis故障',broken,'limiter_unavailable'),
                   ('qdrant','合成Qdrant故障',Limiter(),'"result_code":"service_error"'),
                   ('timeout','合成超时',Limiter(),'"code":"timeout"'),
                   ('midstream','合成中途错误',Limiter(),'"code":"service_error"')]
            with patch('routers.ai_v1.runtime.get',new=AsyncMock()) as runtime, \
                 patch('crud.news_cache.get_cache_news_list',new=AsyncMock(return_value=None)), \
                 patch('crud.news_cache.set_cache_news_list',new=AsyncMock()):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                    for index,(label,question,limiter,expected) in enumerate(modes):
                        runtime.return_value=(ChatExecution(requests,limiter,deadline=3,heartbeat_interval=1),Service())
                        response=await client.post(f'/api/v1/ai/conversations/{conversation}/stream',
                            headers={'Authorization':'synthetic','Idempotency-Key':f'synthetic-fault-{index:02d}'},
                            json={'question':question})
                        self.assertEqual(response.status_code,200,label)
                        self.assertIn(expected,response.text,label)
                        if label=='midstream':
                            self.assertIn('event: delta',response.text)
                            self.assertNotIn('event: done',response.text)
                        listing=await client.get('/api/news/list',params={'categoryId':1})
                        detail=await client.get('/api/news/detail',params={'id':1})
                        self.assertEqual(listing.status_code,200,label)
                        self.assertEqual(detail.status_code,200,label)
                        self.assertTrue(any(item['id']==1 for item in listing.json()['data']['list']),label)
                        self.assertEqual(detail.json()['data']['id'],1,label)
                    async with sessions() as session:
                        rows=(await session.execute(select(ChatRequestState))).scalars().all()
                        self.assertEqual(len(rows),4)
                        self.assertEqual(sorted(row.status for row in rows),['failed','failed','failed','interrupted'])
        finally:
            await engine.dispose()
            with connection.cursor() as cursor: cursor.execute(f'DROP DATABASE {name}')
            connection.close()
