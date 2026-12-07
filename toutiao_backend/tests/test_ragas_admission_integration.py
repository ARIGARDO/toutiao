"""RAGAS + isolated MySQL/Redis with synthetic content and fake model."""
import asyncio, os, socket, tempfile, unittest
from pathlib import Path
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4
import pymysql
import redis.asyncio as redis
from dotenv import dotenv_values
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
from langchain_core.messages import AIMessage
from config.db_conf import async_engine
from models.users import Base,User
from services.conversations.store import ConversationStore
from services.chat.execution import ChatExecution
from services.chat.limits import ChatLimiter,AdmissionRejected
from services.chat.requests import RequestStore
from evaluation.budget_guard import CallBudget,guarded_manager
from evaluation.ragas_faithfulness import _faithfulness_admitted
from tests.test_llm_conf import settings
ROOT=Path(__file__).resolve().parents[2]

@unittest.skipUnless(os.getenv('S05_RAGAS_TESTS')=='1','isolated RAGAS, Redis and MySQL required')
class RagasAdmissionIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_admitted_faithfulness_retains_lease(self):
        name='s05_ragas_'+uuid4().hex[:12]; namespace='s05ragas:'+uuid4().hex
        config=dotenv_values(ROOT/'.env')
        conn=pymysql.connect(host='127.0.0.1',port=3306,user='root',password=config['MYSQL_ROOT_PASSWORD'],autocommit=True)
        with conn.cursor() as cursor: cursor.execute(f'CREATE DATABASE {name} CHARACTER SET utf8mb4')
        engine=create_async_engine(async_engine.url.set(database=name,username='root',password=config['MYSQL_ROOT_PASSWORD']))
        sessions=async_sessionmaker(engine,expire_on_commit=False)
        client=redis.Redis(host='127.0.0.1',port=6379,decode_responses=True); limiter=ChatLimiter(client,namespace=namespace)
        entered=asyncio.Event(); release=asyncio.Event(); observed=[]; task=None
        original_connect=socket.socket.connect
        def localhost_only(sock,address):
            if isinstance(address,tuple) and address[0] not in ('127.0.0.1','::1','localhost'):
                raise RuntimeError('external network blocked')
            return original_connect(sock,address)
        class FakeModel:
            def with_structured_output(self,schema,**kwargs): self.schema=schema; return self
            async def ainvoke(self,prompt):
                observed.append(self.schema.__name__)
                if len(observed)==1:
                    entered.set(); await release.wait()
                    result=self.schema(statements=['人工事实'])
                else:
                    result=self.schema.model_validate({'statements':[{'statement':'人工事实','reason':'人工证据支持','verdict':1}]})
                return {'parsed':result,'raw':AIMessage(content='synthetic',usage_metadata={'input_tokens':20,'output_tokens':10,'total_tokens':30})}
        @asynccontextmanager
        async def fake_factory(spec,policy): yield FakeModel()
        try:
            async with engine.begin() as connection: await connection.run_sync(Base.metadata.create_all)
            async with sessions.begin() as session: session.add(User(id=1,username='synthetic-ragas',password='x',phone='1'))
            store=ConversationStore(sessions); conversation=await store.create(1,'人工测试','test')
            with tempfile.TemporaryDirectory() as temp:
                budget=CallBudget(Path(temp)/'journal',max_calls=2,max_cost='1',input_price='1',output_price='1',input_reserve=8192,output_reserve=2048,model_id='test')
                try:
                    manager=guarded_manager(settings(),budget,factory=fake_factory)
                    async def operation(request_id,capability):
                        turn=await store.begin_turn(1,conversation,'人工问题',settings(),request_scope={})
                        await store.commit_answer(1,conversation,turn,'人工回答',[],request_id=request_id)
                        score=await _faithfulness_admitted(manager=manager,capability=capability,question='人工问题',response='人工回答',contexts=['人工证据'])
                        return {'status':'complete','score':score}
                    with patch.object(socket.socket,'connect',localhost_only):
                        task=asyncio.create_task(ChatExecution(RequestStore(sessions),limiter,heartbeat_interval=1).run(
                            1,conversation,'ragas-test-key-01',{'question':'人工问题'},operation,with_admission=True,with_capability=True))
                        await asyncio.wait_for(entered.wait(),10)
                        await asyncio.sleep(1.2)
                        with self.assertRaises(AdmissionRejected) as rejected: await limiter.acquire(1,'ragas-test-key-02')
                        self.assertEqual(rejected.exception.code,'user_busy')
                        release.set(); result=await asyncio.wait_for(task,10)
                        self.assertEqual(result['result']['score'],1.0)
                        self.assertEqual(result['state']['status'],'completed')
                        self.assertEqual(budget.calls,2)
                        lease=await limiter.acquire(1,'ragas-test-key-03'); await limiter.release(lease)
                finally:
                    release.set()
                    if task and not task.done(): task.cancel(); await asyncio.gather(task,return_exceptions=True)
                    budget.close()
        finally:
            await engine.dispose()
            async for key in client.scan_iter(match=namespace+':*'): await client.delete(key)
            await client.aclose()
            with conn.cursor() as cursor: cursor.execute(f'DROP DATABASE {name}')
            conn.close()
