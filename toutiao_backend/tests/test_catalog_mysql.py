"""Real database catalogue pagination and citation persistence in a disposable schema."""
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from uuid import uuid4
import pymysql
from dotenv import dotenv_values
from sqlalchemy.ext.asyncio import async_sessionmaker,create_async_engine
from config.db_conf import async_engine
from models.users import Base as UserBase, User
from models.news import Base as NewsBase, News, Category
from services.conversations.store import ConversationStore
from services.agent.catalog import build_catalog
from services.indexing.source import NewsSource

ROOT=Path(__file__).resolve().parents[2]

@unittest.skipUnless(os.getenv('S04_MYSQL_TESTS')=='1','disposable MySQL database required')
class CatalogMysqlTests(unittest.IsolatedAsyncioTestCase):
    async def test_catalog_count_pagination_scope_and_citations(self):
        name='s04_catalog_'+uuid4().hex[:12]
        creds=dotenv_values(ROOT/'.env')
        conn=pymysql.connect(host='127.0.0.1',port=3306,user='root',password=creds['MYSQL_ROOT_PASSWORD'],autocommit=True)
        with conn.cursor() as cursor: cursor.execute(f'CREATE DATABASE {name} CHARACTER SET utf8mb4')
        engine=create_async_engine(async_engine.url.set(database=name,username='root',password=creds['MYSQL_ROOT_PASSWORD']))
        sessions=async_sessionmaker(engine,expire_on_commit=False)
        try:
            async with engine.begin() as db:
                await db.run_sync(UserBase.metadata.create_all)
                await db.run_sync(NewsBase.metadata.create_all)
            async with sessions.begin() as db:
                db.add(User(id=1,username='fixture',password='test',phone='1'))
                db.add_all([Category(id=1,name='科技',sort_order=1),Category(id=2,name='体育',sort_order=2)])
                await db.flush()
                db.add_all([News(title=f'新闻{i}',content=f'这是第{i}条新闻。后续内容。',category_id=1) for i in range(53)])
                db.add(News(title='其他分类',content='其他内容。',category_id=2))
            source=NewsSource(sessions)
            first=await build_catalog(sessions,source,category_name='科技')
            second=await build_catalog(sessions,source,category_id=1,page=2)
            self.assertEqual((first['total'],len(first['citations']),first['has_more']),(53,50,True))
            self.assertEqual(first['status'],'partial')
            self.assertEqual(second['status'],'complete')
            self.assertEqual((len(second['citations']),second['has_more']),(3,False))
            self.assertEqual(len({c.news_id for c in first['citations']} | {c.news_id for c in second['citations']}),53)
            self.assertNotIn('其他分类',first['answer'])
            self.assertEqual((await build_catalog(sessions,source,category_id=2,category_name='科技'))['status'],'clarification_required')
            store=ConversationStore(sessions); cid=await store.create(1,'测试','test')
            turn=await store.begin_turn(1,cid,'列出科技新闻',SimpleNamespace(select=lambda _:None),request_scope={})
            await store.commit_answer(1,cid,turn,first['answer'],first['citations'])
            history=await store.history(1,cid,detailed=True)
            self.assertEqual(len(history[-1]['citations']),50)
            self.assertEqual([item['label'] for item in history[-1]['citations']], [f'E{i}' for i in range(1,51)])
            self.assertTrue(all(item['snapshot'] for item in history[-1]['citations']))
            with self.assertRaises(LookupError): await store.history(2,cid)
        finally:
            await engine.dispose()
            with conn.cursor() as cursor: cursor.execute(f'DROP DATABASE {name}')
            conn.close()
