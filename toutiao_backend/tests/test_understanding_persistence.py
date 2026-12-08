"""Disposable MySQL coverage for persisted, owner-scoped pending tasks."""
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from uuid import uuid4
import pymysql
from dotenv import dotenv_values
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from config.db_conf import async_engine
from models.users import Base, User
from services.conversations.store import ConversationStore
from services.memory import MemoryService

ROOT=Path(__file__).resolve().parents[2]

@unittest.skipUnless(os.getenv('S04_MYSQL_TESTS')=='1', 'disposable MySQL database required')
class PendingPersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def test_refresh_isolation_completion_and_topic_switch(self):
        name='s04_pending_'+uuid4().hex[:12]
        credentials=dotenv_values(ROOT/'.env')
        conn=pymysql.connect(host='127.0.0.1',port=3306,user='root',password=credentials['MYSQL_ROOT_PASSWORD'],autocommit=True)
        with conn.cursor() as cursor: cursor.execute(f'CREATE DATABASE {name} CHARACTER SET utf8mb4')
        engine=create_async_engine(async_engine.url.set(database=name,username='root',password=credentials['MYSQL_ROOT_PASSWORD']))
        sessions=async_sessionmaker(engine,expire_on_commit=False)
        try:
            async with engine.begin() as db: await db.run_sync(Base.metadata.create_all)
            async with sessions.begin() as db:
                db.add_all([User(id=1,username='one',password='test',phone='1'),User(id=2,username='two',password='test',phone='2')])
            store=ConversationStore(sessions)
            first=await store.create(1,'one','test'); other=await store.create(1,'other','test')
            settings=SimpleNamespace(select=lambda _:None)
            turn=await store.begin_turn(1,first,'比较两个事件',settings,request_scope={})
            pending={'question':'比较两个事件','objectives':['比较'],'pending':['第二个事件'],'clarification':'另一个事件是什么？'}
            await store.commit_answer(1,first,turn,'另一个事件是什么？',[],task_state=pending)
            # A new service instance simulates reloading the browser and backend context.
            fresh=MemoryService(sessions,None)
            self.assertEqual((await fresh.snapshot(1,first))['pending_task'],pending)
            self.assertIsNone((await fresh.snapshot(1,other))['pending_task'])
            with self.assertRaises(LookupError): await fresh.snapshot(2,first)
            turn=await store.begin_turn(1,first,'换个话题',settings,request_scope={})
            await store.commit_answer(1,first,turn,'新话题的回答',[])
            self.assertIsNone((await MemoryService(sessions,None).snapshot(1,first))['pending_task'])
        finally:
            await engine.dispose()
            with conn.cursor() as cursor: cursor.execute(f'DROP DATABASE {name}')
            conn.close()
