"""Opt-in isolated MySQL tests for S04 ownership, history and versioning."""
import asyncio
import os
from pathlib import Path
import unittest
from uuid import uuid4
import pymysql
from dotenv import dotenv_values
from sqlalchemy import select, inspect
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
from config.db_conf import async_engine
from models.users import Base, User
from models.conversation import Conversation, ChatMessage, AnswerVersion, ConversationSummary, CitationSnapshot
from scripts.init_conversations import ensure_schema
from services.conversations.store import ConversationStore

ROOT = Path(__file__).resolve().parents[2]


@unittest.skipUnless(os.getenv('S04_MYSQL_TESTS') == '1', 'explicit isolated MySQL test required')
class ConversationTests(unittest.IsolatedAsyncioTestCase):
    async def test_migration_matches_unsigned_user_primary_key(self):
        name='s04_unsigned_'+uuid4().hex[:12]
        credentials=dotenv_values(ROOT/'.env')
        connection=pymysql.connect(host='127.0.0.1',port=3306,user='root',
                                   password=credentials['MYSQL_ROOT_PASSWORD'],autocommit=True)
        with connection.cursor() as cursor:
            cursor.execute(f'CREATE DATABASE {name} CHARACTER SET utf8mb4')
            cursor.execute(f'CREATE TABLE {name}.user (id INT UNSIGNED PRIMARY KEY)')
        engine=create_async_engine(async_engine.url.set(database=name,username='root',
                                   password=credentials['MYSQL_ROOT_PASSWORD']))
        try:
            async with engine.begin() as db_conn:
                await ensure_schema(db_conn)
                await ensure_schema(db_conn)
                for table in ('ai_conversation','ai_chat_request'):
                    columns=await db_conn.run_sync(lambda sync: inspect(sync).get_columns(table))
                    user_id=next(c for c in columns if c['name']=='user_id')
                    self.assertTrue(user_id['type'].unsigned)
        finally:
            await engine.dispose()
            with connection.cursor() as cursor: cursor.execute(f'DROP DATABASE {name}')
            connection.close()

    async def test_ownership_history_versions_and_cascade(self):
        name = 's04_test_' + uuid4().hex[:12]
        credentials = dotenv_values(ROOT / '.env')
        connection = pymysql.connect(host='127.0.0.1', port=3306, user='root',
                                     password=credentials['MYSQL_ROOT_PASSWORD'], autocommit=True)
        with connection.cursor() as cursor:
            cursor.execute(f'CREATE DATABASE {name} CHARACTER SET utf8mb4')
        engine = create_async_engine(async_engine.url.set(database=name, username='root',
            password=credentials['MYSQL_ROOT_PASSWORD']), connect_args={'init_command': "SET time_zone='+00:00'"})
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with sessions.begin() as session:
                session.add_all([User(id=1, username='test1', password='test', phone='1'),
                                 User(id=2, username='test2', password='test', phone='2')])
            store = ConversationStore(sessions)
            conversation = await store.create(1, '自编会话', 'test-model')
            with self.assertRaises(LookupError):
                await store.history(2, conversation)
            with self.assertRaises(LookupError):
                await store.append(2, conversation, 'user', '越权')
            with self.assertRaises(LookupError):
                await store.rename(2,conversation,'越权修改')
            await store.rename(1,conversation,'已更名')
            with self.assertRaises(ValueError):
                await store.append(1, conversation, 'system', '非法角色')
            with self.assertRaises(ValueError):
                await store.append(1, conversation, 'user', '中' * 30000)
            await asyncio.gather(*(store.append(1, conversation, 'user', f'并发消息{i}') for i in range(4)))
            assistant = await store.append(1, conversation, 'assistant', '第一版')
            original = await store.history(1, conversation)
            self.assertEqual([x[1] for x in original], [1,2,3,4,5])
            async with sessions.begin() as session:
                row = await session.get(Conversation, conversation)
                session.add(ConversationSummary(conversation_id=conversation, through_sequence=2,
                    conversation_revision=row.revision, model_id=row.model_id, content='摘要', valid=True))
            generation_state = await store.state(1, conversation)
            await store.regenerate(1, conversation, assistant, '第二版',
                                   expected_revision=generation_state['revision'], expected_model=generation_state['model_id'])
            with self.assertRaises(RuntimeError):
                await store.regenerate(1, conversation, assistant, '过期结果',
                                       expected_revision=generation_state['revision'], expected_model=generation_state['model_id'])
            generation_state = await store.state(1, conversation)
            await store.change_model(1, conversation, 'new-model')
            with self.assertRaises(RuntimeError):
                await store.regenerate(1, conversation, assistant, '旧模型结果',
                                       expected_revision=generation_state['revision'], expected_model=generation_state['model_id'])
            self.assertEqual((await store.history(1, conversation))[-1][3], '第二版')
            async with sessions() as session:
                self.assertEqual((await session.get(ChatMessage, assistant)).content, '第一版')
                versions = (await session.execute(select(AnswerVersion).where(AnswerVersion.message_id==assistant))).scalars().all()
                self.assertEqual(len(versions), 2)
                summary = (await session.execute(select(ConversationSummary))).scalar_one()
                self.assertFalse(summary.valid)
            async with sessions.begin() as session:
                session.add(CitationSnapshot(answer_version_id=versions[0].id,label='E1',news_id=1,
                    title='旧快照',source_revision='a'*64,start=0,end=1,text='甲',source_spans=[[0,1]]))
            # Simulate the T01 old schema on the disposable database, then upgrade twice.
            async with engine.begin() as db_conn:
                await db_conn.exec_driver_sql('ALTER TABLE ai_citation_snapshot DROP COLUMN source_spans')
                await db_conn.exec_driver_sql('ALTER TABLE ai_message DROP COLUMN request_scope')
                await ensure_schema(db_conn)
                await ensure_schema(db_conn)
                columns=await db_conn.run_sync(lambda sync:{c['name'] for c in inspect(sync).get_columns('ai_citation_snapshot')})
                self.assertIn('source_spans',columns)
                message_columns=await db_conn.run_sync(lambda sync:{c['name'] for c in inspect(sync).get_columns('ai_message')})
                self.assertIn('request_scope',message_columns)
            async with sessions() as session:
                snapshot=(await session.execute(select(CitationSnapshot))).scalar_one()
                self.assertIsNone(snapshot.source_spans)
                self.assertEqual(snapshot.text,'甲')
                self.assertIsNone((await session.get(ChatMessage,assistant)).request_scope)
            concurrent_state = await store.state(1, conversation)
            results = await asyncio.gather(*(store.regenerate(1, conversation, assistant, value,
                expected_revision=concurrent_state['revision'], expected_model=concurrent_state['model_id'])
                for value in ('并发甲', '并发乙')), return_exceptions=True)
            self.assertEqual(sum(isinstance(value, str) for value in results), 1)
            self.assertEqual(sum(isinstance(value, RuntimeError) for value in results), 1)
            with self.assertRaises(LookupError):
                await store.remove(2, conversation)
            await store.remove(1, conversation)
            async with sessions() as session:
                self.assertIsNone(await session.get(ChatMessage, assistant))
        finally:
            await engine.dispose()
            with connection.cursor() as cursor:
                cursor.execute(f'DROP DATABASE {name}')
            connection.close()
