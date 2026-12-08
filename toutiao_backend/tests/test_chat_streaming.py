import asyncio
import json
import os
import unittest
from contextlib import aclosing
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
import httpx
from fastapi import FastAPI
from models.users import User
from routers.ai_v1 import router, ai_user
from services.chat.streaming import frame, stream_answer
from services.chat.execution import ChatExecution
from services.chat.limits import ChatLimiter, AdmissionRejected
from uuid import uuid4
import redis.asyncio as redis


def parse(data):
    lines=data.decode().splitlines()
    return lines[0][7:], json.loads(lines[1][6:])


class StreamingTests(unittest.IsolatedAsyncioTestCase):
    async def test_events_are_provisional_until_result_is_committed(self):
        class Execution:
            requests=SimpleNamespace(append_partial=AsyncMock())
            async def run(self,user,conversation,key,payload,operation):
                result=await operation('request-1')
                return {'duplicate':False,'request_id':'request-1','state':{'status':'completed'},'result':result}
        class Service:
            async def answer(self,auth,conversation,request,*,request_id,on_delta):
                await on_delta('中文[E1]')
                return {'status':'complete','answer':'中文[E1]','citations':[{'label':'E1'}]}
        execution=Execution()
        events=[parse(item) async for item in stream_answer(execution,Service(),user_id=1,authorization='token',
                    conversation_id='c',key='a'*16,payload={'request':{'question':'x'}})]
        self.assertEqual([e[0] for e in events],['start','status','status','delta','sources','usage','done'])
        self.assertEqual(events[3][1],{'text':'中文[E1]','provisional':True})
        self.assertTrue(events[4][1]['validated'])
        self.assertEqual(events[5][1],{'usage':None,'source':'unknown'})
        self.assertEqual(events[-1][1]['state']['status'],'completed')
        execution.requests.append_partial.assert_awaited_once_with(1,'request-1','中文[E1]')

    async def test_disconnect_cancels_work(self):
        cancelled=asyncio.Event()
        class Execution:
            async def run(self,*args):
                try: await asyncio.Event().wait()
                finally: cancelled.set()
        async with aclosing(stream_answer(Execution(),None,user_id=1,authorization='token',conversation_id='c',
                                           key='a'*16,payload={})) as stream:
            await anext(stream)
            await anext(stream)
        self.assertTrue(cancelled.is_set())

    async def test_disconnect_does_not_cancel_draining_worker_twice(self):
        draining=asyncio.Event(); release=asyncio.Event(); finished=asyncio.Event(); second=[]
        class Execution:
            async def run(self,*args):
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    draining.set()
                    try: await release.wait()
                    except asyncio.CancelledError: second.append(True)
                    finally: finished.set()
        with patch('services.chat.execution._CLEANUP_TIMEOUT',0.01):
            async with aclosing(stream_answer(Execution(),None,user_id=1,authorization='token',
                                conversation_id='c',key='a'*16,payload={})) as stream:
                await anext(stream); await anext(stream)
            self.assertTrue(draining.is_set())
            self.assertFalse(finished.is_set())
            release.set()
            await asyncio.wait_for(finished.wait(),1)
            self.assertEqual(second,[])

    @unittest.skipUnless(os.getenv('S05_REDIS_TESTS')=='1','isolated Redis required')
    async def test_real_redis_lease_remains_until_cancelled_work_drains(self):
        client=redis.Redis(host='127.0.0.1',port=6379,decode_responses=True)
        namespace='s05stream:'+uuid4().hex
        limiter=ChatLimiter(client,namespace=namespace)
        release=asyncio.Event(); drained=asyncio.Event()
        class Requests:
            async def claim(self,*args): return {'id':'request-1'}
            async def transition(self,*args): pass
            async def read(self,*args): return {'status':'generating'}
        class Service:
            async def answer(self,*args,**kwargs):
                try: await asyncio.Event().wait()
                except asyncio.CancelledError:
                    try: await release.wait()
                    finally: drained.set()
        try:
            execution=ChatExecution(Requests(),limiter)
            with patch('services.chat.execution._CLEANUP_TIMEOUT',0.01):
                async with aclosing(stream_answer(execution,Service(),user_id=1,authorization='t',
                      conversation_id='c',key='stream-key-00001',payload={'request':{}})) as stream:
                    while True:
                        event,data=parse(await asyncio.wait_for(anext(stream),2))
                        if event=='status' and data['state']=='generating':
                            await asyncio.sleep(0.05)
                            break
                with self.assertRaises(AdmissionRejected) as rejected:
                    await limiter.acquire(1,'stream-key-00002')
                self.assertEqual(rejected.exception.code,'user_busy')
                release.set()
                await asyncio.wait_for(drained.wait(),2)
                # Wait for the background coordinator to finish releasing admission.
                for _ in range(100):
                    try:
                        acquired=await limiter.acquire(1,'stream-key-00003')
                        break
                    except AdmissionRejected as error:
                        if error.code!='user_busy': raise
                        await asyncio.sleep(0.01)
                else: self.fail('admission not released after work drained')
                await limiter.release(acquired)
        finally:
            release.set()
            async for key in client.scan_iter(match=namespace+':*'): await client.delete(key)
            await client.aclose()

    async def test_errors_are_terminal_and_sanitized(self):
        class Execution:
            async def run(self,*args): raise RuntimeError('secret')
        events=[parse(item) async for item in stream_answer(Execution(),None,user_id=1,authorization='token',
                                            conversation_id='c',key='a'*16,payload={})]
        self.assertEqual(events[-1],('error',{'code':'service_error'}))
        self.assertNotIn('secret',str(events))

    async def test_partial_storage_failure_does_not_emit_unsaved_delta(self):
        class Execution:
            requests=SimpleNamespace(append_partial=AsyncMock(side_effect=ConnectionError('private')))
            async def run(self,user,conversation,key,payload,operation):
                return await operation('request-1')
        class Service:
            async def answer(self,*args,on_delta,**kwargs):
                await on_delta('人工片段')
        events=[parse(item) async for item in stream_answer(Execution(),Service(),user_id=1,authorization='token',
                    conversation_id='c',key='a'*16,payload={'request':{'question':'x'}})]
        self.assertNotIn('delta',[event for event,_ in events])
        self.assertEqual(events[-1],('error',{'code':'service_error'}))
        self.assertNotIn('private',str(events))

    def test_frame_json_encodes_newlines_and_unicode(self):
        self.assertEqual(parse(frame('delta',{'text':'新闻\n行'}))[1]['text'],'新闻\n行')
        with self.assertRaises(ValueError): frame('bad',{})

    async def test_route_validates_headers_and_returns_sse(self):
        app=FastAPI(); app.include_router(router)
        app.dependency_overrides[ai_user]=lambda: User(id=1)
        class Execution:
            async def run(self,user,conversation,key,payload,operation):
                return {'duplicate':True,'id':'existing','status':'completed'}
        with patch('routers.ai_v1.runtime.get',new=AsyncMock(return_value=(Execution(),None))), \
             patch('routers.ai_v1.runtime.get_agent',new=AsyncMock(return_value=object())), \
             patch('routers.ai_v1.ConversationStore.state',new=AsyncMock(return_value={'model_id':'test'})):
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),base_url='http://test') as client:
                path='/api/v1/ai/conversations/c/stream'
                headers={'Authorization':'test','Idempotency-Key':'x'*16}
                self.assertEqual((await client.post(path,headers={**headers,'Idempotency-Key':'x'},json={'question':'test'})).status_code,422)
                self.assertEqual((await client.post(path,headers=headers,json={'question':'  '})).status_code,422)
                result=await client.post(path,headers=headers,json={'question':'测试'})
                self.assertEqual(result.status_code,200)
                self.assertTrue(result.headers['content-type'].startswith('text/event-stream'))
                self.assertIn('"duplicate":true',result.text)
