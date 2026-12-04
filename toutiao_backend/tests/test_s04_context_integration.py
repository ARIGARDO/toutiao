"""Isolated S02/S03/S04 original-context chain against MySQL and Qdrant."""
import asyncio
import json
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from uuid import uuid4
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from unittest.mock import AsyncMock, patch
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
from services.rag.reference import ReferenceDraft
from services.answer import AnswerService
from services.conversations.store import ConversationStore
from sqlalchemy import func, select
from models.conversation import ChatMessage, ConversationSummary
from fastapi import HTTPException
from services.chat.execution import ChatExecution
from services.chat.requests import RequestStore
from services.chat.limits import ChatLimiter
from services.chat.streaming import stream_answer
import redis.asyncio as redis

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
                session.add_all([News(id=1,title='自编长新闻',content='人工新闻2024年A123。'*150,category_id=1,
                                      publish_time=datetime(2024,2,29,4)),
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
                    status='complete',answer='人工新闻2024年A123。[E1]'),usage=None,usage_source='unknown')),
                generate=AsyncMock(return_value=SimpleNamespace(text='历史对话主题是人工测试。')))
            class Reranker:
                async def infer(self,pairs): return [1.0]*len(pairs)
            search=SearchCoordinator(RetrievalService(SearchBranches(store,model),indexer,Reranker()))
            conversation=await ConversationStore(sessions).create(1,'测试会话','synthetic-model')
            history_store=ConversationStore(sessions)
            for i in range(10):
                await history_store.append(1,conversation,'user',f'历史问题{i}'+('人工测试'*5))
                await history_store.append(1,conversation,'assistant',f'历史回答{i}'+('人工测试'*5))
            answer_service=AnswerService(sessions,manager,search)
            if os.getenv('S05_REDIS_TESTS')=='1':
                client=redis.Redis(host='127.0.0.1',port=6379,decode_responses=True)
                namespace='s05chain:'+uuid4().hex
                try:
                    chained=await ConversationStore(sessions).create(1,'请求绑定','synthetic-model')
                    execution=ChatExecution(RequestStore(sessions),ChatLimiter(client,namespace=namespace))
                    payload={'operation':'answer','question':'A123','news_id':1,'model_id':'synthetic-model'}
                    async def operation(request_id):
                        return await answer_service.answer('synthetic-token-1',chained,
                            {'question':'A123','news_id':1},request_id=request_id)
                    completed=await execution.run(1,chained,'s05-e2e-key-00001',payload,operation)
                    self.assertEqual(completed['state']['status'],'completed')
                    self.assertEqual(completed['state']['answer_version_id'],completed['result']['answer_version_id'])
                    duplicate=await execution.run(1,chained,'s05-e2e-key-00001',payload,operation)
                    self.assertTrue(duplicate['duplicate'])
                    self.assertEqual(duplicate['answer_version_id'],completed['result']['answer_version_id'])
                    async def fake_stream(messages,**kwargs):
                        for value in ('{"answer":"人工新闻', '2024年A123。[E1]",', '"status":"complete"}'):
                            yield SimpleNamespace(done=False,text=value)
                        yield SimpleNamespace(done=True,usage=None,usage_source='unknown')
                    manager.stream=fake_stream
                    streaming_conversation=await ConversationStore(sessions).create(1,'流式请求','synthetic-model')
                    stream_payload={'request':{'question':'A123','news_id':1}}
                    frames=[frame.decode() async for frame in stream_answer(execution,answer_service,
                        user_id=1,authorization='synthetic-token-1',conversation_id=streaming_conversation,
                        key='s05-stream-key-001',payload=stream_payload)]
                    events=[(frame.splitlines()[0][7:],json.loads(frame.splitlines()[1][6:])) for frame in frames]
                    self.assertIn('delta',[name for name,_ in events])
                    self.assertIn('sources',[name for name,_ in events])
                    self.assertEqual(events[-1][0],'done')
                    self.assertEqual(events[-1][1]['state']['status'],'completed')
                    self.assertEqual(events[-1][1]['state']['answer_version_id'],
                                     events[-1][1]['result']['answer_version_id'])
                finally:
                    async for key in client.scan_iter(match=namespace+':*'): await client.delete(key)
                    await client.aclose()
            with self.assertRaises(HTTPException):
                await answer_service.answer('invalid-token',conversation,{'question':'A123'})
            with self.assertRaises(LookupError):
                await answer_service.answer('synthetic-token-2',conversation,{'question':'A123'})
            with self.assertRaises(ValueError):
                await answer_service.answer('synthetic-token-1',conversation,{'question':'A123','user_id':2})
            answer=await answer_service.answer('synthetic-token-1',conversation,{'question':'A123','news_id':1})
            self.assertEqual(answer['status'],'complete')
            self.assertEqual(answer['memory_status'],'summarized')
            manager.generate.assert_awaited_once()
            self.assertEqual(answer['citations'][0].news_id,1)
            detailed=await history_store.history(1,conversation,detailed=True)
            self.assertEqual(detailed[-1]['answer_version_id'],answer['answer_version_id'])
            self.assertEqual(detailed[-1]['citations'][0]['label'],'E1')
            self.assertEqual(detailed[-1]['citations'][0]['source_status'],'unknown')
            async with sessions() as session:
                saved=(await session.execute(select(CitationSnapshot).where(
                    CitationSnapshot.answer_version_id==answer['answer_version_id']))).scalar_one()
                self.assertEqual(saved.news_id,1)
                self.assertTrue(saved.source_spans)
                self.assertIsNone(saved.source_url)
                self.assertEqual(await session.scalar(select(func.count()).select_from(ChatMessage).where(
                    ChatMessage.conversation_id==conversation)),22)
                self.assertIsNotNone((await session.execute(select(ConversationSummary).where(
                    ConversationSummary.conversation_id==conversation,ConversationSummary.valid.is_(True)))).scalar_one_or_none())
            conversations=ConversationStore(sessions)
            snapshot=await conversations.citation_history(1,conversation,answer['answer_version_id'],source)
            self.assertEqual(snapshot[0]['source_status'],'current')
            with self.assertRaises(LookupError):
                await conversations.citation_history(2,conversation,answer['answer_version_id'],source)
            other_session=await conversations.create(1,'另一个会话','synthetic-model')
            with self.assertRaises(LookupError):
                await conversations.citation_history(1,other_session,answer['answer_version_id'],source)
            regenerated=await answer_service.regenerate('synthetic-token-1',conversation)
            self.assertEqual(regenerated['status'],'complete')
            self.assertEqual(regenerated['message_id'],answer['message_id'])
            self.assertNotEqual(regenerated['answer_version_id'],answer['answer_version_id'])
            self.assertEqual(regenerated['citations'][0].news_id,1)
            async with sessions() as session:
                self.assertEqual(await session.scalar(select(func.count()).select_from(CitationSnapshot).where(
                    CitationSnapshot.answer_version_id.in_([answer['answer_version_id'],regenerated['answer_version_id']]))),2)
                self.assertEqual(await session.scalar(select(func.count()).select_from(ChatMessage).where(
                    ChatMessage.conversation_id==conversation)),22)
            relative_conversation=await conversations.create(1,'跨月重生成','synthetic-model')
            relative=await answer_service.answer('synthetic-token-1',relative_conversation,
                {'question':'昨天发布的A123新闻','news_id':1},
                now=datetime(2024,3,1,15,tzinfo=ZoneInfo('Asia/Shanghai')))
            self.assertEqual(relative['status'],'complete')
            with patch.object(search,'search',new_callable=AsyncMock,return_value={
                    'status':'ok','_criteria':None,'time_kind':'event','evidence':[]}):
                mismatch=await answer_service.regenerate('synthetic-token-1',relative_conversation)
            self.assertEqual(mismatch['status'],'scope_changed')
            relative_again=await answer_service.regenerate('synthetic-token-1',relative_conversation)
            self.assertEqual(relative_again['status'],'complete')
            self.assertEqual(relative_again['citations'][0].news_id,1)
            empty_history=await conversations.create(1,'缺少指代','synthetic-model')
            clarified=await answer_service.answer('synthetic-token-1',empty_history,{'question':'它发布了什么？'})
            self.assertEqual(clarified['reason'],'unresolved_reference')
            follow_conversation=await conversations.create(1,'指代','synthetic-model')
            await conversations.append(1,follow_conversation,'user','A123 有什么新闻？')
            await conversations.append(1,follow_conversation,'assistant','这是之前的回答。')
            async def resolve_or_answer(messages,schema,**kwargs):
                value=(ReferenceDraft(reference='A123') if schema is ReferenceDraft else
                       AnswerDraft(status='complete',answer='人工新闻有报道。[E1]'))
                return SimpleNamespace(structured=value,usage=None,usage_source='unknown')
            manager.structured=AsyncMock(side_effect=resolve_or_answer)
            with self.assertRaises(LookupError):
                await answer_service.answer('synthetic-token-2',follow_conversation,{'question':'它发布了什么？'})
            follow=await answer_service.answer('synthetic-token-1',follow_conversation,{'question':'它发布了什么？'})
            self.assertEqual(follow['status'],'complete')
            self.assertEqual(follow['reference_status'],'resolved')
            repeat=await answer_service.regenerate('synthetic-token-1',follow_conversation)
            self.assertEqual(repeat['status'],'complete')
            self.assertEqual(repeat['reference_status'],'reused')
            before=manager.structured.await_count
            new_topic=await answer_service.answer('synthetic-token-1',follow_conversation,{'question':'人工新闻有哪些报道？'})
            self.assertEqual(new_topic['reference_status'],'not_needed')
            self.assertEqual(manager.structured.await_count,before+1)
            failure_conversation=await conversations.create(1,'摘要失败','synthetic-model')
            for i in range(10):
                await conversations.append(1,failure_conversation,'user',f'旧问题{i}'+('人工测试'*5))
                await conversations.append(1,failure_conversation,'assistant',f'旧回答{i}'+('人工测试'*5))
            manager.generate=AsyncMock(side_effect=RuntimeError('summary failure'))
            fallback=await answer_service.answer('synthetic-token-1',failure_conversation,
                                                 {'question':'A123','news_id':1})
            self.assertEqual(fallback['status'],'complete')
            self.assertEqual(fallback['memory_status'],'summary_failed')
            async with sessions() as session:
                self.assertEqual(await session.scalar(select(func.count()).select_from(ConversationSummary).where(
                    ConversationSummary.conversation_id==failure_conversation)),0)
            manager.structured=AsyncMock(return_value=SimpleNamespace(structured=AnswerDraft(
                status='complete',answer='伪造事实[E999]'),usage=None,usage_source='unknown'))
            invalid=await answer_service.answer('synthetic-token-1',failure_conversation,
                                                {'question':'A123','news_id':1})
            self.assertEqual(invalid['status'],'insufficient')
            self.assertEqual(invalid['citations'],[])
            race_conversation=await conversations.create(1,'生成并发','synthetic-model')
            entered=asyncio.Event(); release=asyncio.Event()
            async def delayed(*args,**kwargs):
                entered.set(); await release.wait()
                return SimpleNamespace(structured=AnswerDraft(status='complete',answer='人工新闻。[E1]'),
                                       usage=None,usage_source='unknown')
            manager.structured=AsyncMock(side_effect=delayed)
            pending=asyncio.create_task(answer_service.answer('synthetic-token-1',race_conversation,
                                                              {'question':'A123','news_id':1}))
            await asyncio.wait_for(entered.wait(),timeout=30)
            await conversations.append(1,race_conversation,'user','并发新问题')
            release.set()
            with self.assertRaises(RuntimeError):
                await pending
            registry=await EvidenceRegistry.register(indexer,result,criteria=scope,budget=8000)
            self.assertTrue(registry.items)
            foreign,_=store.client.scroll(store.collection,scroll_filter=store.news_filter(2),limit=1,with_payload=True)
            denied=await builder.build([{'id':str(foreign[0].id)}],criteria=scope,budget=8000)
            self.assertEqual(denied,[])
            stale_conversation=await conversations.create(1,'证据过期','synthetic-model')
            async def update_during_generation(*args,**kwargs):
                async with sessions.begin() as session:
                    row=await session.get(News,1)
                    row.content='新闻已更新。'
                return SimpleNamespace(structured=AnswerDraft(status='complete',answer='人工新闻。[E1]'),
                                       usage=None,usage_source='unknown')
            manager.structured=AsyncMock(side_effect=update_during_generation)
            stale=await answer_service.answer('synthetic-token-1',stale_conversation,
                                              {'question':'A123','news_id':1})
            self.assertEqual(stale['status'],'stale_evidence')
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
            try:
                if any(x.alias_name==name for x in store.client.get_aliases().aliases):
                    store.client.update_collection_aliases([models.DeleteAliasOperation(delete_alias=models.DeleteAlias(alias_name=name))])
                if store.client.collection_exists(store.collection): store.client.delete_collection(store.collection)
            finally:
                try:
                    store.close()
                finally:
                    await engine.dispose()
                    try:
                        with conn.cursor() as cursor: cursor.execute(f'DROP DATABASE {name}')
                    finally:
                        conn.close()
