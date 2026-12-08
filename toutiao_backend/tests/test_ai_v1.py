"""S05 API tests in an isolated MySQL schema."""
import os
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import uuid4
from datetime import datetime,timedelta
import httpx
import pymysql
from dotenv import dotenv_values
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
from config.db_conf import async_engine,get_db
from models.users import Base,User,UserToken
from models.conversation import Conversation
from routers.ai_v1 import router,verified_model,ai_user
from fastapi import HTTPException
from tests.test_llm_conf import settings_data,settings
from utils.auth import get_current_user
from services.chat.requests import RequestStore

ROOT=Path(__file__).resolve().parents[2]


class ModelWhitelistTests(unittest.TestCase):
    def test_actual_config_requires_both_capabilities(self):
        data=settings_data()
        data['default_model']='agnes-flash'
        data['models'][0].update(id='agnes-flash',model='agnes-3.0-flash')
        self.assertEqual(verified_model(settings(data),'agnes-flash').id,'agnes-flash')
        data['models'][0]['capabilities']['structured_output']=False
        data['models'][0]['capabilities']['structured_method']=None
        with self.assertRaises(HTTPException): verified_model(settings(data),'agnes-flash')

    def test_configured_ollama_model_is_selectable(self):
        data=settings_data()
        data['default_model']='ollama-qwen3'
        data['models'][0].update(id='ollama-qwen3',model='qwen3:8b')
        self.assertEqual(verified_model(settings(data),'ollama-qwen3').model,'qwen3:8b')


@unittest.skipUnless(os.getenv('S05_MYSQL_TESTS')=='1','isolated MySQL required')
class ApiTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_scoped_crud_and_model_whitelist(self):
        name='s05_api_'+uuid4().hex[:12]
        config=dotenv_values(ROOT/'.env')
        connection=pymysql.connect(host='127.0.0.1',port=3306,user='root',password=config['MYSQL_ROOT_PASSWORD'],autocommit=True)
        with connection.cursor() as cursor: cursor.execute(f'CREATE DATABASE {name} CHARACTER SET utf8mb4')
        engine=create_async_engine(async_engine.url.set(database=name,username='root',password=config['MYSQL_ROOT_PASSWORD']))
        sessions=async_sessionmaker(engine,expire_on_commit=False)
        app=FastAPI(); app.include_router(router)
        actor={'id':1}
        async def user(): return User(id=actor['id'])
        app.dependency_overrides[ai_user]=user
        selected=SimpleNamespace(id='agnes-flash',model='agnes-3.0-flash',label='Agnes',
            capabilities=SimpleNamespace(streaming=True,structured_output=True,structured_method='json_schema',token_counter='unknown'))
        settings=SimpleNamespace(select=lambda _:selected)
        try:
            async with engine.begin() as conn: await conn.run_sync(Base.metadata.create_all)
            async with sessions.begin() as session:
                session.add_all([User(id=1,username='api1',password='test',phone='1'),
                                 User(id=2,username='api2',password='test',phone='2')])
                await session.flush()
                session.add(UserToken(user_id=1,token='synthetic-s05-token',expires_at=datetime.now()+timedelta(hours=1)))
            with patch('routers.ai_v1.AsyncSessionLocal',sessions),patch('routers.ai_v1.load_model_settings',return_value=settings):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                    self.assertEqual((await client.post('/api/v1/ai/conversations',json={'title':'测试','model_id':'unverified'})).status_code,400)
                    selected.capabilities.structured_output=False
                    self.assertEqual((await client.get('/api/v1/ai/models')).json()['models'],[])
                    self.assertEqual((await client.post('/api/v1/ai/conversations',json={'title':'测试','model_id':'agnes-flash'})).status_code,400)
                    selected.capabilities.structured_output=True
                    r=await client.post('/api/v1/ai/conversations',json={'title':'测试','model_id':'agnes-flash'})
                    self.assertEqual(r.status_code,201); conversation=r.json()['id']
                    request=await RequestStore(sessions).claim(1,conversation,'k'*16,{'operation':'test'})
                    self.assertEqual((await client.get('/api/v1/ai/requests/'+request['id'])).json()['status'],'pending')
                    self.assertEqual(len((await client.get('/api/v1/ai/conversations')).json()['conversations']),1)
                    actor['id']=2
                    self.assertEqual((await client.get('/api/v1/ai/requests/'+request['id'])).status_code,404)
                    self.assertEqual((await client.get('/api/v1/ai/conversations/'+conversation)).status_code,404)
                    self.assertEqual((await client.patch('/api/v1/ai/conversations/'+conversation,json={'title':'越权'})).status_code,404)
                    self.assertEqual((await client.delete('/api/v1/ai/conversations/'+conversation)).status_code,404)
                    actor['id']=1
                    self.assertEqual((await client.patch('/api/v1/ai/conversations/'+conversation,json={'title':'新标题'})).status_code,200)
                    self.assertEqual((await client.delete('/api/v1/ai/conversations/'+conversation)).status_code,204)
                    del app.dependency_overrides[ai_user]
                    async def database():
                        async with sessions() as session: yield session
                    app.dependency_overrides[get_db]=database
                    self.assertEqual((await client.get('/api/v1/ai/conversations')).status_code,401)
                    self.assertEqual((await client.get('/api/v1/ai/conversations',headers={'Authorization':'invalid'})).status_code,401)
                    self.assertEqual((await client.get('/api/v1/ai/conversations',headers={'Authorization':'synthetic-s05-token'})).status_code,200)
        finally:
            await engine.dispose()
            with connection.cursor() as cursor: cursor.execute(f'DROP DATABASE {name}')
            connection.close()
