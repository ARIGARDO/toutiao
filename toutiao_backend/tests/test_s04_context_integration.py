"""Isolated S02/S03/S04 original-context chain against MySQL and Qdrant."""
import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from uuid import uuid4
import pymysql
from dotenv import dotenv_values
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from qdrant_client import models
from config.db_conf import async_engine
from models.news import Base, Category, News
from models.index_task import IndexBase
from services.indexing.source import NewsSource
from services.indexing.queue import TaskQueue
from services.indexing.engine import Indexer
from services.rag.local_models import LocalModel
from services.rag.chunking import Chunker
from services.rag.vector_store import VectorStore
from services.rag.context import ContextBuilder
from services.rag.evidence import EvidenceRegistry

ROOT=Path(__file__).resolve().parents[2]


@unittest.skipUnless(os.getenv('S04_MYSQL_TESTS')=='1','isolated MySQL and Qdrant required')
class ContextIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_neighbor_expansion_scope_and_revisions(self):
        name='s04_context_'+uuid4().hex[:12]
        config=dotenv_values(ROOT/'.env')
        conn=pymysql.connect(host='127.0.0.1',port=3306,user='root',password=config['MYSQL_ROOT_PASSWORD'],autocommit=True)
        with conn.cursor() as cursor:
            cursor.execute(f'CREATE DATABASE {name} CHARACTER SET utf8mb4')
        engine=create_async_engine(async_engine.url.set(database=name,username='root',password=config['MYSQL_ROOT_PASSWORD']),
                                   connect_args={'init_command':"SET time_zone='+00:00'"})
        sessions=async_sessionmaker(engine,expire_on_commit=False)
        store=VectorStore('http://127.0.0.1:16333','v1',identity='s04-synthetic',alias=name)
        model=LocalModel(ROOT/'.runtime/s01-models/bge-large-zh-v1.5',device='cpu')
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
                await connection.run_sync(IndexBase.metadata.create_all)
            async with sessions.begin() as session:
                session.add(Category(id=1,name='人工分类'))
                await session.flush()
                session.add_all([News(id=1,title='自编长新闻',content='人工新闻2024年A123。'*150,category_id=1),
                                 News(id=2,title='自编短新闻',content='人工短文2024年A123。',category_id=1)])
            source=NewsSource(sessions); queue=TaskQueue(sessions,store.collection,name)
            await queue.initialize()
            indexer=Indexer(source,queue,Chunker(await asyncio.to_thread(lambda:model.tokenizer)),model,store)
            built=await indexer.rebuild()
            self.assertGreater(built['points'],2)
            points,_=store.client.scroll(store.collection,scroll_filter=store.news_filter(1),limit=100,with_payload=True)
            candidate=next(p for p in points if p.payload['chunk_index']==1)
            scope=models.Filter(must=[models.FieldCondition(key='news_id',match=models.MatchValue(value=1))])
            builder=ContextBuilder(indexer)
            result=await builder.build([{'id':str(candidate.id)}],criteria=scope,budget=8000)
            self.assertTrue(result)
            self.assertTrue(all(span.news_id==1 for span in result))
            self.assertIn('2024',result[0].text)
            self.assertEqual(result[0].start,0)
            document=await source.read(1)
            self.assertEqual(result[0].text,document.clean.text[result[0].start:result[0].end])
            self.assertEqual(result[0].source_spans,document.clean.spans[result[0].start:result[0].end])
            registry=await EvidenceRegistry.register(indexer,result,criteria=scope,budget=8000)
            self.assertTrue(registry.items)
            foreign,_=store.client.scroll(store.collection,scroll_filter=store.news_filter(2),limit=1,with_payload=True)
            denied=await builder.build([{'id':str(foreign[0].id)}],criteria=scope,budget=8000)
            self.assertEqual(denied,[])
            async with sessions.begin() as session:
                row=await session.get(News,1)
                row.content='新闻已更新。'
            self.assertEqual((await EvidenceRegistry.register(indexer,result,criteria=scope,budget=8000)).items,())
        finally:
            await asyncio.to_thread(model.close)
            if any(x.alias_name==name for x in store.client.get_aliases().aliases):
                store.client.update_collection_aliases([models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=name))])
            if store.client.collection_exists(store.collection): store.client.delete_collection(store.collection)
            store.close(); await engine.dispose()
            with conn.cursor() as cursor: cursor.execute(f'DROP DATABASE {name}')
            conn.close()
