"""Isolated MySQL + Redis lease test with synthetic model and evidence only."""
import asyncio
import os
import tempfile
import unittest
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4
import pymysql
import redis.asyncio as redis
from dotenv import dotenv_values
from langchain_core.messages import AIMessage
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
from config.db_conf import async_engine
from models.users import Base,User
from services.chat.execution import ChatExecution
from services.chat.limits import ChatLimiter,AdmissionRejected
from services.chat.requests import RequestStore
from services.conversations.store import ConversationStore
from services.rag.evidence import Evidence
from evaluation.budget_guard import CallBudget,guarded_manager
from evaluation.judge import MeteredJudge,JudgeDecision
from tests.test_llm_conf import settings

ROOT=Path(__file__).resolve().parents[2]


@unittest.skipUnless(os.getenv('S05_MYSQL_TESTS')=='1' and os.getenv('S05_REDIS_TESTS')=='1','isolated services required')
class EvaluationLeaseIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_committed_answer_retains_lease_through_fake_judge(self):
        name='s05_judge_'+uuid4().hex[:12]; namespace='s05judge:'+uuid4().hex
        config=dotenv_values(ROOT/'.env')
        conn=pymysql.connect(host='127.0.0.1',port=3306,user='root',password=config['MYSQL_ROOT_PASSWORD'],autocommit=True)
        with conn.cursor() as c: c.execute(f'CREATE DATABASE {name} CHARACTER SET utf8mb4')
        engine=create_async_engine(async_engine.url.set(database=name,username='root',password=config['MYSQL_ROOT_PASSWORD']))
        sessions=async_sessionmaker(engine,expire_on_commit=False)
        client=redis.Redis(host='127.0.0.1',port=6379,decode_responses=True)
        limiter=ChatLimiter(client,namespace=namespace)
        entered=asyncio.Event(); release=asyncio.Event()
        class FakeModel:
            def with_structured_output(self,*args,**kwargs): return self
            async def ainvoke(self,prompt):
                entered.set(); await release.wait()
                return {'parsed':JudgeDecision(supported=True,reason='人工证据'),
                        'raw':AIMessage(content='ok',usage_metadata={'input_tokens':10,'output_tokens':5,'total_tokens':15})}
        @asynccontextmanager
        async def fake_factory(spec,policy): yield FakeModel()
        try:
            async with engine.begin() as c: await c.run_sync(Base.metadata.create_all)
            async with sessions.begin() as session: session.add(User(id=1,username='judge-test',password='x',phone='1'))
            store=ConversationStore(sessions); conversation=await store.create(1,'人工测试','test')
            execution=ChatExecution(RequestStore(sessions),limiter,heartbeat_interval=1)
            evidence=Evidence('E1',1,'人工标题',None,'人工证据',0,4,((0,1),(1,2),(2,3),(3,4)),'a'*64,('p',),'/news/detail/1')
            with tempfile.TemporaryDirectory() as temp:
                budget=CallBudget(Path(temp)/'journal',max_calls=1,max_cost='1',input_price='1',output_price='1',
                                  input_reserve=8192,output_reserve=2048,model_id='test')
                try:
                    judge=MeteredJudge(guarded_manager(settings(),budget,factory=fake_factory))
                    async def operation(request_id,admission):
                        turn=await store.begin_turn(1,conversation,'人工问题',settings(),request_scope={})
                        saved=await store.commit_answer(1,conversation,turn,'人工回答[E1]',[evidence],request_id=request_id)
                        decision=await judge.score(question='人工问题',response='人工回答',contexts=['人工证据'],
                            c65_confirmed=True,human_review_confirmed=True,cost_authorized=True,limiter=limiter,admission=admission)
                        return {'status':'complete','saved':saved,'supported':decision.supported}
                    task=asyncio.create_task(execution.run(1,conversation,'isolated-key-0001',{'question':'人工问题'},operation,with_admission=True))
                    await asyncio.wait_for(entered.wait(),5)
                    await asyncio.sleep(1.2)
                    with self.assertRaises(AdmissionRejected) as blocked: await limiter.acquire(1,'isolated-key-0002')
                    self.assertEqual(blocked.exception.code,'user_busy')
                    release.set(); result=await asyncio.wait_for(task,5)
                    self.assertEqual(result['state']['status'],'completed')
                    self.assertTrue(result['result']['supported'])
                    acquired=await limiter.acquire(1,'isolated-key-0003')
                    await limiter.release(acquired)
                finally: release.set(); budget.close()
        finally:
            await engine.dispose()
            async for key in client.scan_iter(match=namespace+':*'): await client.delete(key)
            await client.aclose()
            with conn.cursor() as c: c.execute(f'DROP DATABASE {name}')
            conn.close()
