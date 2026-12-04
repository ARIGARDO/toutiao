"""Durable request idempotency against an isolated MySQL database."""
import asyncio,os,unittest
from pathlib import Path
from uuid import uuid4
from types import SimpleNamespace
import pymysql
from dotenv import dotenv_values
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
from scripts.init_conversations import ensure_schema
from config.db_conf import async_engine
from models.users import Base,User
from models.chat_request import ChatRequestState
from services.chat.requests import RequestStore,RequestConflict
from services.conversations.store import ConversationStore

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
            await service.transition(1,request,'generating','cancelled')
            with self.assertRaises(ValueError): await service.transition(1,request,'generating','completed')
            self.assertEqual((await service.claim(1,first,'a'*16,payload))['status'],'cancelled')
            turn=await conversations.begin_turn(1,first,'测试',SimpleNamespace(select=lambda _:None),request_scope={})
            active=await service.claim(1,first,'z'*16,{'operation':'answer','question':'测试'})
            await service.transition(1,active['id'],'pending','generating')
            with self.assertRaises(RuntimeError):
                await conversations.commit_answer(1,first,turn,'回答',[],request_id='f'*32)
            self.assertEqual(len(await conversations.history(1,first)),1)
            answer=await conversations.commit_answer(1,first,turn,'回答',[],request_id=active['id'])
            async with sessions() as session:
                row=await session.get(ChatRequestState,active['id'])
                self.assertEqual(row.status,'completed')
                self.assertEqual(row.answer_version_id,answer['answer_version_id'])
            async with engine.begin() as db:
                await db.exec_driver_sql('ALTER TABLE ai_chat_request DROP COLUMN answer_version_id')
                await ensure_schema(db)
                await ensure_schema(db)
            async with sessions() as session:
                row=await session.get(ChatRequestState,active['id'])
                self.assertEqual(row.status,'completed')
                self.assertIsNone(row.answer_version_id)
            duplicate=await service.claim(1,first,'z'*16,{'operation':'answer','question':'测试'})
            self.assertEqual(duplicate['status'],'completed_unlinked')
        finally:
            await engine.dispose()
            with conn.cursor() as c: c.execute(f'DROP DATABASE {name}')
            conn.close()
