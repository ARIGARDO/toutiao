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
