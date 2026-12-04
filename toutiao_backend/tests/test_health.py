import unittest
from unittest.mock import AsyncMock, patch
import httpx
from fastapi import FastAPI
from routers.health import router

class HealthTests(unittest.IsolatedAsyncioTestCase):
    async def test_news_readiness_independent_of_ai(self):
        app=FastAPI(); app.include_router(router)
        with patch('routers.health.news_probe',new=AsyncMock()), \
             patch('routers.health.redis_probe',new=AsyncMock(side_effect=RuntimeError('secret'))), \
             patch('routers.health.vector_probe',new=AsyncMock()):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                self.assertEqual((await client.get('/health/live')).json(),{'status':'ok'})
                result=await client.get('/health/ready')
                self.assertEqual(result.status_code,200)
                self.assertEqual(result.json(),{'news':'ok','ai_dependencies':{'redis':'unavailable','qdrant':'ok'},'ai_model':'not_checked'})
                self.assertNotIn('secret',result.text)

    async def test_database_failure_marks_readiness_unavailable(self):
        app=FastAPI(); app.include_router(router)
        with patch('routers.health.news_probe',new=AsyncMock(side_effect=RuntimeError('database credentials'))), \
             patch('routers.health.redis_probe',new=AsyncMock()), \
             patch('routers.health.vector_probe',new=AsyncMock()):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                result=await client.get('/health/ready')
                self.assertEqual(result.status_code,503)
                self.assertEqual(result.json()['news'],'unavailable')
                self.assertNotIn('credentials',result.text)

class RedisConfigTests(unittest.TestCase):
    def test_environment_isolated_configuration_and_defaults(self):
        import os
        import subprocess
        import sys
        env={**os.environ,'REDIS_HOST':'redis-test','REDIS_PORT':'6380','REDIS_DB':'2'}
        output=subprocess.check_output([sys.executable,'-c',
            'from config.cache_conf import redis_client; print(redis_client.connection_pool.connection_kwargs["host"],redis_client.connection_pool.connection_kwargs["port"],redis_client.connection_pool.connection_kwargs["db"])'],env=env,text=True)
        self.assertEqual(output.strip(),'redis-test 6380 2')


class ProbeSchemaTests(unittest.IsolatedAsyncioTestCase):
    async def test_news_probe_checks_both_business_tables(self):
        from routers.health import news_probe
        from unittest.mock import MagicMock
        session=MagicMock()
        session.__aenter__=AsyncMock(return_value=session)
        session.__aexit__=AsyncMock(return_value=None)
        session.execute=AsyncMock()
        with patch('routers.health.AsyncSessionLocal',return_value=session):
            await news_probe()
        queries=[str(call.args[0]) for call in session.execute.await_args_list]
        self.assertEqual(queries,['SELECT id FROM news LIMIT 0','SELECT id FROM news_category LIMIT 0'])

    @unittest.skipUnless(__import__('os').getenv('S05_MYSQL_TESTS')=='1','isolated MySQL required')
    async def test_missing_news_tables_report_unavailable(self):
        from pathlib import Path
        from uuid import uuid4
        import pymysql
        from dotenv import dotenv_values
        from sqlalchemy.ext.asyncio import create_async_engine,async_sessionmaker
        from config.db_conf import async_engine
        from routers.health import news_probe,probe
        credentials=dotenv_values(Path(__file__).resolve().parents[2]/'.env')
        name='s05_health_'+uuid4().hex[:12]
        conn=pymysql.connect(host='127.0.0.1',user='root',password=credentials['MYSQL_ROOT_PASSWORD'],autocommit=True)
        with conn.cursor() as cursor: cursor.execute(f'CREATE DATABASE {name}')
        engine=create_async_engine(async_engine.url.set(database=name,username='root',password=credentials['MYSQL_ROOT_PASSWORD']))
        try:
            with patch('routers.health.AsyncSessionLocal',async_sessionmaker(engine)):
                self.assertEqual(await probe(news_probe),'unavailable')
        finally:
            await engine.dispose()
            with conn.cursor() as cursor: cursor.execute(f'DROP DATABASE {name}')
            conn.close()
