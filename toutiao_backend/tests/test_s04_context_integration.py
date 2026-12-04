"""Isolated S02/S03/S04 original-context chain against MySQL and Qdrant."""
import asyncio
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from uuid import uuid4
from datetime import datetime, timedelta
from unittest.mock import AsyncMock
import pymysql
from dotenv import dotenv_values
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from qdrant_client import models
from config.db_conf import async_engine
from models.news import Base, Category, News
from models.users import Base as UserBase, User, UserToken
from models.conversation import CitationSnapshot
from models.index_task import IndexBase
from services.indexing.source import NewsSource
from services.indexing.queue import TaskQueue
from services.indexing.engine import Indexer
from services.rag.local_models import LocalModel
from services.rag.chunking import Chunker
from services.rag.vector_store import VectorStore
from services.rag.context import ContextBuilder
from services.rag.evidence import EvidenceRegistry
from services.rag.retrieval import SearchBranches, RetrievalService
from services.rag.search import SearchCoordinator
from services.rag.generation import AnswerDraft
from services.answer import AnswerService
from services.conversations.store import ConversationStore
from sqlalchemy import select
from fastapi import HTTPException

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
                await connection.run_sync(UserBase.metadata.create_all)
            async with sessions.begin() as session:
                session.add(Category(id=1,name='人工分类'))
                await session.flush()
                session.add_all([News(id=1,title='自编长新闻',content='人工新闻2024年A123。'*150,category_id=1),
                                 News(id=2,title='自编短新闻',content='人工短文2024年A123。',category_id=1)])
                session.add_all([User(id=1,username='qa-user1',password='test',phone='1'),
                                 User(id=2,username='qa-user2',password='test',phone='2')])
                await session.flush()
                session.add_all([UserToken(user_id=1,token='synthetic-token-1',expires_at=datetime.now()+timedelta(hours=1)),
                                 UserToken(user_id=2,token='synthetic-token-2',expires_at=datetime.now()+timedelta(hours=1))])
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
            spec=SimpleNamespace(capabilities=SimpleNamespace(context_window=8192),max_output_tokens=256)
            manager=SimpleNamespace(settings=SimpleNamespace(select=lambda _:spec),
                structured=AsyncMock(return_value=SimpleNamespace(structured=AnswerDraft(
                    status='complete',answer='人工新闻2024年A123。[E1]'),usage=None,usage_source='unknown')))
            class Reranker:
                async def infer(self,pairs): return [1.0]*len(pairs)
            search=SearchCoordinator(RetrievalService(SearchBranches(store,model),indexer,Reranker()))
            conversation=await ConversationStore(sessions).create(1,'测试会话','synthetic-model')
            answer_service=AnswerService(sessions,manager,search)
            with self.assertRaises(HTTPException):
                await answer_service.answer('invalid-token',conversation,{'question':'A123'})
            with self.assertRaises(LookupError):
                await answer_service.answer('synthetic-token-2',conversation,{'question':'A123'})
            with self.assertRaises(ValueError):
                await answer_service.answer('synthetic-token-1',conversation,{'question':'A123','user_id':2})
            answer=await answer_service.answer('synthetic-token-1',conversation,{'question':'A123','news_id':1})
            self.assertEqual(answer['status'],'complete')
            self.assertEqual(answer['citations'][0].news_id,1)
            async with sessions() as session:
                saved=(await session.execute(select(CitationSnapshot))).scalar_one()
                self.assertEqual(saved.news_id,1)
                self.assertTrue(saved.source_spans)
                self.assertIsNone(saved.source_url)
            conversations=ConversationStore(sessions)
            snapshot=await conversations.citation_history(1,conversation,answer['answer_version_id'],source)
            self.assertEqual(snapshot[0]['source_status'],'current')
            with self.assertRaises(LookupError):
                await conversations.citation_history(2,conversation,answer['answer_version_id'],source)
            registry=await EvidenceRegistry.register(indexer,result,criteria=scope,budget=8000)
            self.assertTrue(registry.items)
            foreign,_=store.client.scroll(store.collection,scroll_filter=store.news_filter(2),limit=1,with_payload=True)
            denied=await builder.build([{'id':str(foreign[0].id)}],criteria=scope,budget=8000)
            self.assertEqual(denied,[])
            async with sessions.begin() as session:
                row=await session.get(News,1)
                row.content='新闻已更新。'
            self.assertEqual((await EvidenceRegistry.register(indexer,result,criteria=scope,budget=8000)).items,())
            snapshot=await conversations.citation_history(1,conversation,answer['answer_version_id'],source)
            self.assertEqual(snapshot[0]['source_status'],'changed')
            async with sessions.begin() as session:
                row=await session.get(News,1)
                row.content=' '
            snapshot=await conversations.citation_history(1,conversation,answer['answer_version_id'],source)
            self.assertEqual(snapshot[0]['source_status'],'changed')
            async with sessions.begin() as session:
                await session.delete(await session.get(News,1))
            snapshot=await conversations.citation_history(1,conversation,answer['answer_version_id'],source)
            self.assertEqual(snapshot[0]['source_status'],'missing')
        finally:
            await asyncio.to_thread(model.close)
            if any(x.alias_name==name for x in store.client.get_aliases().aliases):
                store.client.update_collection_aliases([models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=name))])
            if store.client.collection_exists(store.collection): store.client.delete_collection(store.collection)
            store.close(); await engine.dispose()
            with conn.cursor() as cursor: cursor.execute(f'DROP DATABASE {name}')
            conn.close()
