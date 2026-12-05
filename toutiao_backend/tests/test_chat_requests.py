"""Durable request idempotency against an isolated MySQL database."""
import asyncio,os,unittest
from pathlib import Path
from uuid import uuid4
from types import SimpleNamespace
from unittest.mock import patch
from sqlalchemy import text
import pymysql
from dotenv import dotenv_values
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
from scripts.init_conversations import ensure_schema
from config.db_conf import async_engine
from models.users import Base,User
from models.chat_request import ChatRequestState
from services.chat.requests import RequestStore,RequestConflict
from services.conversations.store import ConversationStore
from services.chat.execution import ChatExecution,OutcomeUnknown
from tests.test_chat_execution import Limiter
from services.chat.guard import RequestGuard,guard_scope

ROOT=Path(__file__).resolve().parents[2]


@unittest.skipUnless(os.getenv('S05_MYSQL_TESTS')=='1','isolated MySQL required')
class RequestTests(unittest.IsolatedAsyncioTestCase):
    async def test_idempotency_owner_and_terminal_fencing(self):
        name='s05_req_'+uuid4().hex[:12]; config=dotenv_values(ROOT/'.env')
        conn=pymysql.connect(host='127.0.0.1',port=3306,user='root',password=config['MYSQL_ROOT_PASSWORD'],autocommit=True)
        with conn.cursor() as c: c.execute(f'CREATE DATABASE {name} CHARACTER SET utf8mb4')
        engine=create_async_engine(async_engine.url.set(database=name,username='root',password=config['MYSQL_ROOT_PASSWORD']))
        sessions=async_sessionmaker(engine,expire_on_commit=False)
        try:
            async with engine.begin() as c: await c.run_sync(Base.metadata.create_all)
            async with sessions.begin() as s: s.add_all([User(id=1,username='req1',password='x',phone='1'),User(id=2,username='req2',password='x',phone='2')])
            conversations=ConversationStore(sessions); first=await conversations.create(1,'一','model')
            second=await conversations.create(1,'二','model'); service=RequestStore(sessions)
            payload={'question':'新闻','scope':'all'}
            results=await asyncio.gather(*(service.claim(1,first,'a'*16,payload) for _ in range(2)))
            self.assertEqual(results[0]['id'],results[1]['id'])
            self.assertEqual(sum(bool(x.get('duplicate')) for x in results),1)
            with self.assertRaises(RequestConflict): await service.claim(1,second,'a'*16,payload)
            with self.assertRaises(RequestConflict): await service.claim(1,first,'a'*16,{'question':'不同'})
            with self.assertRaises(LookupError): await service.claim(2,first,'b'*16,payload)
            request=results[0]['id']
            with self.assertRaises(LookupError): await service.transition(2,request,'pending','generating')
            await service.transition(1,request,'pending','generating')
            await service.append_partial(1,request,'人工')
            await service.append_partial(1,request,'增量')
            for invalid in ('',None,'中'*20001):
                with self.assertRaises(ValueError): await service.append_partial(1,request,invalid)
            with self.assertRaises(LookupError): await service.append_partial(2,request,'越权')
            self.assertIsNone((await service.read(1,request))['partial_text'])
            await service.transition(1,request,'generating','cancelled')
            partial=await service.read(1,request)
            self.assertEqual(partial['partial_text'],'人工增量')
            self.assertTrue(partial['partial_text_unverified'])
            with self.assertRaises(RequestConflict): await service.append_partial(1,request,'迟到')
            with self.assertRaises(ValueError): await service.transition(1,request,'generating','completed')
            self.assertEqual((await service.claim(1,first,'a'*16,payload))['status'],'cancelled')
            turn=await conversations.begin_turn(1,first,'测试',SimpleNamespace(select=lambda _:None),request_scope={})
            active=await service.claim(1,first,'z'*16,{'operation':'answer','question':'测试'})
            await service.transition(1,active['id'],'pending','generating')
            await service.append_partial(1,active['id'],'完成前内容')
            with guard_scope(RequestGuard(active['id'])):
                with self.assertRaises(RuntimeError):
                    await conversations.commit_answer(1,first,turn,'回答',[],request_id='f'*32)
            self.assertEqual(len(await conversations.history(1,first)),1)
            async with sessions() as session:
                self.assertEqual((await session.get(ChatRequestState,active['id'])).partial_text,'完成前内容')
            with guard_scope(RequestGuard(active['id'])):
                answer=await conversations.commit_answer(1,first,turn,'回答',[],request_id=active['id'])
            async with sessions() as session:
                row=await session.get(ChatRequestState,active['id'])
                self.assertEqual(row.status,'completed')
                self.assertEqual(row.answer_version_id,answer['answer_version_id'])
                self.assertIsNone(row.partial_text)
            async with engine.begin() as db:
                await db.exec_driver_sql('ALTER TABLE ai_chat_request DROP COLUMN answer_version_id')
                await db.exec_driver_sql('ALTER TABLE ai_chat_request DROP COLUMN result_code')
                await db.exec_driver_sql('ALTER TABLE ai_chat_request DROP COLUMN partial_text')
                await ensure_schema(db)
                await ensure_schema(db)
            async with sessions() as session:
                row=await session.get(ChatRequestState,active['id'])
                self.assertEqual(row.status,'completed')
                self.assertIsNone(row.answer_version_id)
            duplicate=await service.claim(1,first,'z'*16,{'operation':'answer','question':'测试'})
            self.assertEqual(duplicate['status'],'completed_unlinked')
            empty=await service.claim(1,first,'n'*16,{'question':'无结果'})
            await service.transition(1,empty['id'],'pending','generating')
            await service.finish_without_answer(1,empty['id'],'no_evidence')
            self.assertEqual((await service.claim(1,first,'n'*16,{'question':'无结果'}))['result_code'],'no_evidence')
            crashed=await service.claim(1,first,'q'*16,{'operation':'answer','question':'中断'})
            await service.transition(1,crashed['id'],'pending','generating')
            await service.append_partial(1,crashed['id'],'崩溃前内容')
            await service.heartbeat(1,crashed['id'])
            self.assertEqual((await service.read(1,crashed['id']))['status'],'generating')
            with self.assertRaises(LookupError): await service.read(2,crashed['id'])
            async with sessions.begin() as session:
                await session.execute(text('UPDATE ai_chat_request SET updated_at=UTC_TIMESTAMP() - INTERVAL 301 SECOND WHERE id=:id'),
                                      {'id':crashed['id']})
            recovered=await service.read(1,crashed['id'])
            self.assertEqual(recovered['status'],'interrupted')
            self.assertEqual(recovered['partial_text'],'崩溃前内容')
            with self.assertRaises(RequestConflict): await service.heartbeat(1,crashed['id'])
            raced=await service.claim(1,first,'r'*16,{'question':'并发取消'})
            await service.transition(1,raced['id'],'pending','generating')
            outcomes=await asyncio.gather(service.append_partial(1,raced['id'],'片段'),
                service.transition(1,raced['id'],'generating','cancelled'),return_exceptions=True)
            self.assertFalse(isinstance(outcomes[1],Exception))
            self.assertTrue(outcomes[0] is None or isinstance(outcomes[0],RequestConflict))
            raced_state=await service.read(1,raced['id'])
            self.assertEqual(raced_state['status'],'cancelled')
            self.assertEqual(raced_state['partial_text'],'片段' if outcomes[0] is None else None)
            observed=[]
            async def slow_completion(request_id):
                turn=await conversations.begin_turn(1,second,'另一个问题',SimpleNamespace(select=lambda _:None),request_scope={})
                try: await asyncio.sleep(10)
                except asyncio.CancelledError:
                    try:
                        await conversations.commit_answer(1,second,turn,'过期答案',[],request_id=request_id)
                    except RuntimeError:
                        observed.append('fenced')
                    raise
            execution=ChatExecution(service,Limiter(),deadline=1,heartbeat_interval=1)
            with self.assertRaises(TimeoutError):
                await execution.run(1,second,'t'*16,{'operation':'answer'},slow_completion)
            self.assertEqual(observed,['fenced'])
            self.assertEqual(len(await conversations.history(1,second)),1)
            third=await conversations.create(1,'数据库恢复','model')
            class UnavailableRead:
                claim=service.claim
                transition=service.transition
                heartbeat=service.heartbeat
                async def read(self,*args,**kwargs): raise ConnectionError('synthetic outage')
            late=[]
            async def outage_completion(request_id):
                turn=await conversations.begin_turn(1,third,'模拟故障',SimpleNamespace(select=lambda _:None),request_scope={})
                try: await asyncio.sleep(10)
                except asyncio.CancelledError:
                    try:
                        await conversations.commit_answer(1,third,turn,'不应提交',[],request_id=request_id)
                    except RuntimeError:
                        late.append('guarded')
                    raise
            with self.assertRaises(TimeoutError):
                await ChatExecution(UnavailableRead(),Limiter(),deadline=1,heartbeat_interval=1).run(
                    1,third,'u'*16,{'operation':'answer'},outage_completion)
            self.assertEqual(late,['guarded'])
            self.assertEqual(len(await conversations.history(1,third)),1)
            fourth=await conversations.create(1,'提交响应丢失','model')
            async def acknowledged_then_error(request_id):
                turn=await conversations.begin_turn(1,fourth,'测试',SimpleNamespace(select=lambda _:None),request_scope={})
                await conversations.commit_answer(1,fourth,turn,'已提交',[],request_id=request_id)
                raise ConnectionError('simulated lost response after committed transaction')
            with self.assertRaises(OutcomeUnknown) as unknown:
                await ChatExecution(service,Limiter(),deadline=2,heartbeat_interval=1).run(
                    1,fourth,'v'*16,{'operation':'answer'},acknowledged_then_error)
            self.assertEqual(unknown.exception.state['status'],'completed')
            self.assertIsNotNone(unknown.exception.state['answer_version_id'])
            self.assertEqual(len(await conversations.history(1,fourth)),2)
            fifth=await conversations.create(1,'提交期间取消','model')
            complete=conversations._complete_request
            async def delay_completion(*args):
                await complete(*args)
                await asyncio.sleep(10)
            async def during_commit(request_id):
                turn=await conversations.begin_turn(1,fifth,'测试',SimpleNamespace(select=lambda _:None),request_scope={})
                return await conversations.commit_answer(1,fifth,turn,'不确定答案',[],request_id=request_id)
            with patch.object(conversations,'_complete_request',side_effect=delay_completion):
                with self.assertRaises(OutcomeUnknown) as unknown:
                    await ChatExecution(service,Limiter(),deadline=1,heartbeat_interval=1).run(
                        1,fifth,'w'*16,{'operation':'answer'},during_commit)
            self.assertEqual(unknown.exception.state['status'],'generating')
            self.assertEqual(len(await conversations.history(1,fifth)),1)
        finally:
            await engine.dispose()
            with conn.cursor() as c: c.execute(f'DROP DATABASE {name}')
            conn.close()
