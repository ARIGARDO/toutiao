import unittest
import httpx
from fastapi import FastAPI
from main import app, retire_legacy_ai


class MountTests(unittest.TestCase):
    def test_authenticated_ai_routes_mounted(self):
        paths=set(app.openapi()['paths'])
        self.assertIn('/api/v1/ai/models',paths)
        self.assertIn('/api/v1/ai/conversations',paths)
        self.assertIn('/api/v1/ai/requests/{request_id}',paths)
        self.assertIn('/health/live',paths)
        self.assertIn('/health/ready',paths)


class LegacyProtectionTests(unittest.IsolatedAsyncioTestCase):
    async def test_legacy_proxy_never_runs_even_if_mounted(self):
        application=FastAPI()
        application.middleware('http')(retire_legacy_ai)
        calls=[]
        @application.post('/api/ai/chat')
        async def legacy():
            calls.append(True)
            return {'unexpected':True}
        @application.get('/api/v1/ai/probe')
        async def current():
            return {'ok':True}
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=application),base_url='http://test') as client:
            for path in ('/api/ai/chat','/api/ai%2Fchat','/api/ai','/api/ai/anything'):
                response=await client.post(path)
                self.assertEqual(response.status_code,410)
            self.assertEqual((await client.get('/api/v1/ai/probe')).json(),{'ok':True})
        self.assertEqual(calls,[])
